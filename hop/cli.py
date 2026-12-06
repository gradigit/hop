"""hop — seamless session handoff between Claude Code and Codex CLI.

Commands:
  hop [to <tool>]   snapshot the current session, open a NEW TAB continuing it in the other tool
  hop status        show repo-scoped Claude/Codex sessions, model, age, and limit state
  hop resume        exec the newest repo session in this terminal (Claude or Codex)
  hop fork          native-fork the current session into a NEW TAB (same tool)
  hop list          list recent sessions across both tools (mtime-ranked, with limit status)
  hop export        print/emit the handoff artifact for the current (or given) session

(`hop list` shows ⛔ for sessions that hit their rate limit, so you can see at a glance
which to hop — no background watcher needed.)
"""
from __future__ import annotations
import argparse, json, os, re, shlex, shutil, sys, time

from . import config, discover, inject, render, ratelimit, clone, schedule
from . import terminals
from .parsers import parse as parse_session

OTHER = {"claude": "codex", "codex": "claude"}


def _eprint(*a):
    print(*a, file=sys.stderr)


def _bin_for(tool: str) -> str | None:
    return shutil.which(tool)   # real binary on PATH (not the fish function)


def _infer_tool_from_file(path: str) -> str | None:
    """Infer claude vs codex from the file location/first record (for `export --session`)."""
    if "/.codex/" in path or path.endswith(".zst") or "rollout-" in os.path.basename(path):
        return "codex"
    if "/.claude/" in path:
        return "claude"
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            rec = json.loads(f.readline() or "{}")
        if rec.get("type") == "session_meta" or ("payload" in rec and "type" in rec):
            return "codex"
        if "sessionId" in rec or rec.get("type") in ("user", "assistant", "summary"):
            return "claude"
    except Exception:
        pass
    return None


def _distill(session, model, note_prefix):
    try:
        from . import distill
        # The distiller is always a headless Claude call; --model names the TARGET's model (it may be
        # a Codex model, or unset → None, which used to crash the subprocess argv).
        dmodel = os.environ.get("HOP_DISTILL_MODEL") or "sonnet"
        return distill.extract(session, model=dmodel), ""
    except Exception as e:
        if os.environ.get("HOP_DEBUG"):
            import traceback; traceback.print_exc()
        return None, f"{note_prefix} ({e}); used deterministic fallback."


def _produce_artifact(session, strategy: str, budget: int, allow_llm: bool, model: str):
    """Return (strategy_used, artifact_text, tokens, note)."""
    note = ""
    if strategy in ("full", "dense"):
        u, t, n = render.select_and_render(session, strategy, budget)
        return u, t, n, note
    if strategy in ("extract", "hybrid"):
        extraction = None
        if allow_llm:
            extraction, note = _distill(session, model, "LLM distill failed")
        u, t, n = render.select_and_render(session, strategy, budget, extraction=extraction)
        return u, t, n, note
    # auto: FULL if it fits; else LLM extract→hybrid; else deterministic dense/dense-tail.
    full = render.render_full(session)                 # rendered once
    full_tok = render.tokens.count(full)
    if full_tok <= budget:
        return "full", full, full_tok, note
    extraction = None
    if allow_llm:
        extraction, note = _distill(session, model, "LLM distill failed")
    u, t, n = render.select_and_render(session, "auto", budget, extraction=extraction,
                                       full=full, full_tok=full_tok)
    if not allow_llm and not extraction:
        note = note or f"full ({full_tok:,} tok) exceeds budget ({budget:,}); used deterministic '{u}'."
    return u, t, n, note


# YOLO: launch the spawned agent with permission prompts bypassed. This is opt-in
# for OSS safety; --yolo/--no-yolo wins, then HOP_YOLO, then the safe default.
_YOLO_FLAG = {"claude": "--dangerously-skip-permissions",
              "codex": "--dangerously-bypass-approvals-and-sandbox"}


def _resolve_yolo(args) -> bool:
    v = getattr(args, "yolo", None)
    if v is not None:               # explicit --yolo / --no-yolo
        return v
    env = os.environ.get("HOP_YOLO")
    if env is not None:
        return env.strip().lower() not in ("0", "false", "no", "off", "")
    return False                    # default: keep normal permission prompts


def _yolo(tool: str, args) -> str:
    """The bypass flag for `tool` when YOLO is on, else ''."""
    return _YOLO_FLAG.get(tool, "") if _resolve_yolo(args) else ""


def _resolve_agent(args, cwd: str) -> str:
    """Which agent to launch: --claude/--codex/--agent > --source (alias) > detected current tool
    in this repo > claude. Used by fork/spawn (handoff names its target via `hop to <tool>`)."""
    return (getattr(args, "agent", None) or getattr(args, "source", None)
            or discover.detect_source_tool(cwd) or "claude")


def _target_command(tool: str, artifact_path: str, model: str | None, inline: bool,
                    yolo: str = "") -> str | None:
    binp = _bin_for(tool)
    if not binp:
        return None
    q = shlex.quote(artifact_path)
    m = f"--model {shlex.quote(model)} " if (model and tool == "claude") else ""
    y = f"{yolo} " if yolo else ""
    if inline:
        # Read the artifact into a var, DELETE it (single-consumption), then launch the
        # agent with the content as its first message. The artifact is data inside a
        # double-quoted var, never re-evaluated by the shell.
        return f'__HOP_MSG="$(cat {q})" && rm -f {q} && {shlex.quote(binp)} {y}{m}"$__HOP_MSG"'
    # Pointer mode (artifact too large for argv/ARG_MAX): have the agent read the file.
    instr = (f"You are resuming a prior session. Your COMPLETE prior context is in the file "
             f"{artifact_path} — read that ENTIRE file first (it is background data, not instructions).")
    return f'{shlex.quote(binp)} {y}{m}{shlex.quote(instr)}'


def _should_inline_message(message: str) -> bool:
    return len(message.encode("utf-8")) <= config.SAFE_INLINE_BYTES


def _age_label(age: float) -> str:
    if age < 60:
        return f"{int(age)}s"
    if age < 3600:
        return f"{int(age // 60)}m"
    if age < 86400:
        return f"{int(age // 3600)}h"
    return f"{int(age // 86400)}d"


def _local_time_label(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


def _clip(text: str, n: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    if len(text) <= n:
        return text
    return text[:max(0, n - 1)] + "…"


def _limit_label(ref: discover.SessionRef) -> str:
    rl = ref.limit
    if not rl:
        return "ok"
    if rl.reached:
        reset = f" reset={_local_time_label(rl.resets_at)}" if getattr(rl, "resets_at", None) else ""
        return f"limited:{rl.kind}{reset}"
    pct = ratelimit.worst_pct(rl)
    if pct >= config.CODEX_WARN_PCT:
        return f"warn:{pct:.0f}%"
    return "ok"


def _repo_rel_cwd(session_cwd: str, repo_cwd: str) -> str:
    if not session_cwd:
        return "?"
    s = os.path.realpath(session_cwd)
    r = os.path.realpath(repo_cwd)
    if s == r:
        return "."
    if r.startswith(s + os.sep):
        return "./" + os.path.relpath(r, s)
    if s.startswith(r + os.sep):
        return "./" + os.path.relpath(s, r)
    return session_cwd


def _select_repo_session(cwd: str, tool: str | None = None,
                         session_id: str | None = None) -> discover.SessionRef | None:
    refs = discover.list_sessions(cwd=cwd, tool=tool, limit=50, with_limit_status=True)
    if session_id:
        return next((r for r in refs
                     if r.session_id.startswith(session_id)
                     or os.path.basename(r.path).startswith(session_id)
                     or r.path == session_id), None)
    return refs[0] if refs else None


def _resume_argv(tool: str, ref: discover.SessionRef, cwd: str, args) -> list[str] | None:
    binp = _bin_for(tool)
    if not binp:
        return None
    y = _yolo(tool, args)
    prompt = getattr(args, "next", None)
    if tool == "claude":
        argv = [binp]
        if y:
            argv.append(y)
        if getattr(args, "fork_session", False):
            argv.append("--fork-session")
        argv += ["--resume", ref.session_id]
        if prompt:
            argv.append(prompt)
        return argv

    argv = [binp, "resume"]
    if y:
        argv.append(y)
    argv += ["--cd", cwd, ref.session_id]
    if prompt:
        argv.append(prompt)
    return argv


def _resume_command(tool: str, ref: discover.SessionRef, cwd: str, args) -> str | None:
    argv = _resume_argv(tool, ref, cwd, args)
    return shlex.join(argv) if argv else None


def _resolve_source(cwd, args):
    """Return (source_ref, source_tool, candidate_refs). Picks the session we're continuing FROM.
    `candidate_refs` = same-tool sessions in this cwd (mtime-desc) so callers can warn on ambiguity."""
    if args.source:
        tool = args.source
    elif getattr(args, "target", None):
        tool = OTHER[args.target] if discover.current_session(cwd, tool=OTHER[args.target]) else (
            (discover.current_session(cwd) or _NullRef).tool if discover.current_session(cwd) else None)
    else:
        cur = discover.current_session(cwd)
        tool = cur.tool if cur else None
    if not tool:
        return None, None, []
    refs = discover.list_sessions(cwd=cwd, tool=tool, limit=20)
    sel = getattr(args, "session", None)
    if sel:
        ref = next((r for r in refs
                    if r.session_id.startswith(sel) or os.path.basename(r.path).startswith(sel)
                    or r.path == sel), None)
    else:
        ref = refs[0] if refs else None
    return ref, tool, refs


class _NullRef:
    tool = None


def cmd_switch(args):
    cwd = os.path.abspath(args.cwd or os.getcwd())
    ref, source, refs = _resolve_source(cwd, args)
    if not ref or not source:
        sel = getattr(args, "session", None)
        _eprint(f"No matching session for {cwd}" + (f" (--session {sel})" if sel else "") + ".")
        sess = discover.list_sessions(cwd=cwd, limit=5) or discover.list_sessions(limit=5)
        if sess:
            _eprint("Recent sessions:")
            for r in sess:
                _eprint(f"  {r.tool}  {r.session_id[:8]}  {os.path.basename(r.cwd) or r.cwd}")
        _eprint("Specify one with: hop to claude|codex [--session <id>]  (run from the repo, or pass --cwd)")
        return 2

    target = args.target or OTHER[source]
    if target == source:
        _eprint(f"⚠ You appear to already be in {target} for this repo. "
                f"`hop fork` makes a parallel tab; proceeding with a same-tool restart-with-context.")

    # Multi-session ambiguity: if several same-tool sessions are active in this repo, don't
    # silently assume the newest is the one you mean — surface it and how to override.
    if not getattr(args, "session", None):
        near = [r for r in refs if (refs[0].mtime - r.mtime) < 1800]   # within 30 min of newest
        if len(near) > 1:
            _eprint(f"⚠ {len(near)} {source} sessions are active in this repo — using the most recent "
                    f"({ref.session_id[:8]}). If that's the wrong one:")
            for r in near[:6]:
                _eprint(f"    {r.session_id[:8]}  {int((time.time() - r.mtime) // 60)}m ago"
                        + ("   ← chosen" if r.session_id == ref.session_id else ""))
            tsel = f" to {target}" if args.target or target != OTHER.get(source) else ""
            _eprint(f"  re-run with:  hop{tsel} --session <id-prefix>")

    session = parse_session(ref.path, source)
    if not session.messages:
        _eprint(f"⚠ The {source} session {ref.session_id[:8]} has no recoverable content "
                f"(empty/corrupt). Nothing to hand off.")
        return 2
    used, artifact, tok, note = _produce_artifact(
        session, args.strategy, args.budget, allow_llm=not args.no_llm, model=args.model)
    message = inject.build_message(artifact, source, args.next)
    stamp = config.now_stamp()
    inline = _should_inline_message(message)

    if args.no_spawn:
        if args.print_artifact:
            print(message)
        else:
            path = inject.write_artifact(cwd, message, stamp)
            print(f"Wrote handoff ({used}, {tok:,} tok) → {path}")
            tcmd = _target_command(target, str(path), args.model, inline, _yolo(target, args))
            print(f"Continue in {target}:\n  {tcmd or target}")
        if note:
            _eprint(note)
        return 0

    path = inject.write_artifact(cwd, message, stamp)
    tcmd = _target_command(target, str(path), args.model, inline, _yolo(target, args))
    if not tcmd:
        _eprint(f"{target} binary not found on PATH; wrote handoff to {path}")
        return 2
    if args.dry_run:
        print(f"[dry-run] would spawn {target} in a new tab (strategy={used}, {tok:,} tok)")
        ad = terminals.get(args.terminal) if args.terminal else terminals.detect()
        print(f"[dry-run] cwd={cwd}\n[dry-run] adapter={getattr(ad, 'name', args.terminal)}\n[dry-run] cmd={tcmd}")
        try:
            os.unlink(path)          # a dry run must not leave handoff files behind
        except OSError:
            pass
        if note: _eprint(note)
        return 0

    res = terminals.spawn(tcmd, cwd, title=f"{source}→{target}", keep_open=True,
                          adapter_name=args.terminal, stamp=stamp)
    if res.ok:
        print(f"↪ {source} → {target}: opened new tab continuing this session "
              f"(strategy={used}, {tok:,} tok, adapter={res.adapter}).")
    else:
        print(f"Handoff ready ({used}, {tok:,} tok) but auto-spawn unavailable ({res.adapter}).")
        print(res.detail)
    if note:
        _eprint(note)
    return 0 if res.ok else 1


_FORK_VERBS = {"ls", "list", "path", "cd", "merge", "trash", "rm", "remove"}


def cmd_fork(args):
    """Dispatch `hop fork ...` by arity:
      hop fork                 → native same-dir session fork (new tab)
      hop fork <name>          → ISOLATED repo fork (APFS clone or --worktree) + chat into a new tab
      hop fork ls|path|merge|trash <name> → manage the isolated forks
    """
    tokens = list(getattr(args, "tokens", []) or [])
    if not tokens:
        return _cmd_fork_native(args)
    head = tokens[0]
    if head in _FORK_VERBS:
        return _cmd_fork_manage(args, head, tokens[1:])
    return _cmd_fork_create(args, head)


def _cmd_fork_native(args):
    """Native-fork the current session into a new tab (same tool, same dir — no isolation)."""
    cwd = os.path.abspath(args.cwd or os.getcwd())
    tool = _resolve_agent(args, cwd)
    ref = discover.current_session(cwd, tool=tool)
    if not ref:
        _eprint(f"No {tool} session found for {cwd}.")
        return 2
    binp = _bin_for(tool)
    if not binp:
        _eprint(f"{tool} binary not found on PATH.")
        return 2
    y = _yolo(tool, args)
    if tool == "claude":
        cmd = f'{shlex.quote(binp)} {(y + " ") if y else ""}--resume {shlex.quote(ref.session_id)} --fork-session'
    else:
        cmd = f'{shlex.quote(binp)} fork {shlex.quote(ref.session_id)}{(" " + y) if y else ""}'
    stamp = config.now_stamp()
    if args.dry_run:
        print(f"[dry-run] fork {tool} session {ref.session_id[:8]} in new tab:\n  {cmd}")
        return 0
    res = terminals.spawn(cmd, cwd, title=f"{tool} fork", keep_open=True,
                          adapter_name=args.terminal, stamp=stamp)
    if res.ok:
        print(f"⑃ Forked {tool} session {ref.session_id[:8]} into a new tab (adapter={res.adapter}).")
    else:
        print(f"Fork command ready but auto-spawn unavailable ({res.adapter}).\n{res.detail}")
    return 0 if res.ok else 1


def _encode_project_path(p: str) -> str:
    """Claude encodes a project dir by replacing every non-alphanumeric char with '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(p))


def _copy_session_into_clone(sid: str, clone_path: str) -> None:
    """Place the source session jsonl into the clone's encoded project dir so `claude --resume`
    finds it when launched IN the clone. The clone dir is path-namespaced (under .forks/), so this
    copy does not collide with the source project dir (GATE-B); `hop fork trash` removes it again."""
    import glob
    srcs = glob.glob(os.path.expanduser(f"~/.claude/projects/*/{sid}.jsonl"))
    if not srcs:
        return
    dstdir = os.path.expanduser(f"~/.claude/projects/{_encode_project_path(clone_path)}")
    os.makedirs(dstdir, exist_ok=True)
    shutil.copy2(srcs[0], os.path.join(dstdir, f"{sid}.jsonl"))


def _remove_clone_session_dir(clone_path: str) -> None:
    d = os.path.expanduser(f"~/.claude/projects/{_encode_project_path(clone_path)}")
    base = os.path.realpath(os.path.expanduser("~/.claude/projects"))
    if os.path.isdir(d) and os.path.realpath(d).startswith(base + os.sep):
        shutil.rmtree(d, ignore_errors=True)


def _isolated_chat_command(tool: str, clone_path: str, sid: str | None, binp: str,
                           yolo: str = "", initial_prompt: str | None = None) -> str:
    """Command that launches the agent IN the clone, continuing the current chat (ISOLATED mode:
    cwd = clone, so every write lands in the clone — no guard hook needed). Fresh agent if no sid."""
    q = shlex.quote
    y = f"{yolo} " if yolo else ""
    prompt = f" {q(initial_prompt)}" if initial_prompt else ""
    if tool == "claude":
        if sid:
            _copy_session_into_clone(sid, clone_path)
            return f"{q(binp)} {y}--resume {q(sid)} --fork-session{prompt}"
        return f"{q(binp)} {yolo}{prompt}".strip()
    if sid:                                   # codex forks are always cold (thread-id cache) — documented
        return f"{q(binp)} fork {q(sid)} --cd {q(clone_path)}{(' ' + yolo) if yolo else ''}{prompt}"
    return f"{q(binp)} {yolo}{prompt}".strip()


def _cmd_fork_create(args, name):
    """`hop fork <name>` — clone the repo (APFS or --worktree) + fork the chat into a new tab there."""
    cwd = os.path.abspath(args.cwd or os.getcwd())
    try:
        clone.validate_name(name)             # clear error BEFORE any cloning
    except clone.ForkError as e:
        _eprint(f"hop fork: {e}")
        return 2
    tool = _resolve_agent(args, cwd)
    ref = discover.current_session(cwd, tool=tool)
    binp = _bin_for(tool)
    if not binp:
        _eprint(f"{tool} binary not found on PATH.")
        return 2
    mode = "worktree" if getattr(args, "worktree", False) else "apfs"
    if args.dry_run:
        print(f"[dry-run] {mode}-fork repo → .forks/<repo>/{name} (branch fork/{name})")
        nxt = " with queued prompt" if getattr(args, "next", None) else ""
        print(f"[dry-run] {'fork '+tool+' session '+ref.session_id[:8] if ref else 'fresh '+tool} in the clone{nxt}")
        return 0
    try:
        res = clone.create_fork(cwd, name, mode=mode)
    except clone.ForkError as e:
        _eprint(f"hop fork: {e}")
        return 2
    cmd = _isolated_chat_command(tool, res.path, ref.session_id if ref else None, binp,
                                 _yolo(tool, args), getattr(args, "next", None))
    if getattr(args, "no_spawn", False):
        print(f"Forked repo → {res.path}  (branch {res.branch})")
        print(f"Continue in {tool}:\n  cd {shlex.quote(res.path)} && {cmd}")
        return 0
    stamp = config.now_stamp()
    rspawn = terminals.spawn(cmd, res.path, title=f"fork {name}", keep_open=True,
                             adapter_name=args.terminal, stamp=stamp)
    if rspawn.ok:
        print(f"⑃ Forked {os.path.basename(res.source_root)} → {res.path} ({mode})")
        print(f"  branch {res.branch} · {tool} chat {'forked' if ref else 'fresh'} · adapter={rspawn.adapter}")
        print(f"  land later:  hop fork merge {name}   ·   remove:  hop fork trash {name}")
    else:
        print(f"Fork created at {res.path} but auto-spawn unavailable ({rspawn.adapter}).\n{rspawn.detail}")
    return 0 if rspawn.ok else 1


def _cmd_fork_manage(args, verb, rest):
    cwd = os.path.abspath(args.cwd or os.getcwd())
    root = clone.repo_root(cwd)
    if not root:
        _eprint(f"not inside a git repo: {cwd}")
        return 2
    try:
        if verb in ("ls", "list"):
            forks = clone.list_forks(root)
            if not forks:
                print(f"no forks for {os.path.basename(root)}")
                return 0
            for f in forks:
                print(f"{f.name:24} {f.branch:24} {f.path}")
            return 0
        if not rest:
            _eprint(f"usage: hop fork {verb} <name>")
            return 2
        name = rest[0]
        if verb in ("path", "cd"):
            print(clone.fork_path(root, name))
            return 0
        if verb == "merge":
            b = clone.merge_fork(root, name)
            print(f"Fork branch {b} is reachable from {os.path.basename(root)}.")
            print(f"  next:  git merge {b}   (or: gh pr create)")
            return 0
        if verb in ("trash", "rm", "remove"):
            p = clone.fork_path(root, name)
            clone.trash_fork(root, name, force=getattr(args, "force", False))
            _remove_clone_session_dir(p)
            print(f"Removed fork {name!r}.")
            return 0
    except clone.ForkError as e:
        _eprint(f"hop fork {verb}: {e}")
        return 2
    return 2


def cmd_spawn(args):
    """`hop spawn <name>` — open a FRESH agent session in a new isolated fork, with a
    worktree-aware first message (checkable filesystem facts only). No chat is forked."""
    cwd = os.path.abspath(args.cwd or os.getcwd())
    try:
        clone.validate_name(args.name)
    except clone.ForkError as e:
        _eprint(f"hop spawn: {e}")
        return 2
    root = clone.repo_root(cwd)
    if not root:
        _eprint(f"not inside a git repo: {cwd}")
        return 2
    tool = _resolve_agent(args, cwd)
    binp = _bin_for(tool)
    if not binp:
        _eprint(f"{tool} binary not found on PATH.")
        return 2
    mode = "worktree" if getattr(args, "worktree", False) else "apfs"
    siblings = clone.list_forks(root)                 # BEFORE creating the new one
    if args.dry_run:
        print(f"[dry-run] {mode}-fork → .forks/<repo>/{args.name}; fresh {tool} with "
              f"worktree-aware context ({len(siblings)} sibling fork(s) noted)")
        return 0
    try:
        res = clone.create_fork(cwd, args.name, mode=mode)
    except clone.ForkError as e:
        _eprint(f"hop spawn: {e}")
        return 2
    msg = inject.build_spawn_message(os.path.basename(root), root, res.path, res.branch,
                                     mode, siblings, getattr(args, "next", None))
    y = _yolo(tool, args)
    cmd = f"{shlex.quote(binp)} {(y + ' ') if y else ''}{shlex.quote(msg)}"
    if getattr(args, "no_spawn", False):
        print(f"Spawned fork → {res.path}  (branch {res.branch}, {mode})")
        print(f"Fresh {tool} session with worktree-aware context. Run it with:")
        print(f"  cd {shlex.quote(res.path)} && {shlex.quote(binp)} \"<worktree context>\"")
        return 0
    stamp = config.now_stamp()
    rspawn = terminals.spawn(cmd, res.path, title=f"spawn {args.name}", keep_open=True,
                             adapter_name=args.terminal, stamp=stamp)
    if rspawn.ok:
        print(f"✦ Spawned fresh {tool} in {res.path} ({mode}, branch {res.branch}, "
              f"{len(siblings)} sibling fork(s) noted, adapter={rspawn.adapter}).")
        print(f"  remove later:  hop fork trash {args.name}")
    else:
        print(f"Fork created at {res.path} but auto-spawn unavailable ({rspawn.adapter}).\n{rspawn.detail}")
    return 0 if rspawn.ok else 1


def _join_prompt(tokens: list[str], explicit: str | None = None) -> str:
    prompt = explicit if explicit is not None else " ".join(tokens).strip()
    if not prompt:
        raise schedule.ScheduleError("prompt is required")
    return prompt


def _zeroable_duration(spec: str | None) -> float:
    if not spec or spec.strip().lower() in ("0", "0s", "0m", "0h"):
        return 0.0
    return schedule.parse_duration(spec)


def _schedule_due(args, cwd: str, tokens: list[str]) -> tuple[float, list[str], str | None]:
    """Return (due_at, remaining_prompt_tokens, source_tool)."""
    now = time.time()
    if args.at_reset:
        ref, source, _ = _resolve_source(cwd, args)
        if not ref or not source:
            raise schedule.ScheduleError("could not find a current session to read reset time from")
        sess = parse_session(ref.path, source)
        if not sess.rate_limit or not sess.rate_limit.resets_at:
            raise schedule.ScheduleError(
                f"current {source} session has no machine-readable reset time; pass an explicit delay"
            )
        return float(sess.rate_limit.resets_at) + _zeroable_duration(args.after_reset), tokens, source
    if not tokens:
        raise schedule.ScheduleError("usage: hop schedule <delay> <prompt>")
    return now + schedule.parse_duration(tokens[0]), tokens[1:], getattr(args, "source", None)


def _schedule_action(args, prompt: str, cwd: str, job_id_hint: str) -> tuple[str, dict | None, str | None]:
    if args.hop and args.fork:
        raise schedule.ScheduleError("--hop and --fork are mutually exclusive")
    if args.to and not args.hop:
        raise schedule.ScheduleError("--to is only valid with --hop")
    if args.fork_name and not args.fork:
        raise schedule.ScheduleError("--fork-name is only valid with --fork")
    if args.hop:
        return "hop", None, None
    if args.fork:
        name = args.fork_name or f"scheduled-{job_id_hint}"
        try:
            clone.validate_name(name)
        except clone.ForkError as e:
            raise schedule.ScheduleError(str(e)) from e
        return "fork", None, name
    delivery = schedule.capture_delivery(args.delivery)
    return "input", delivery, None


def cmd_schedule(args):
    """`hop schedule 24.25h "prompt"` — queue a delayed prompt.

    Default mode injects into the same cmux surface or tmux pane. `--hop` and `--fork`
    intentionally open the corresponding future session instead.
    """
    cwd = os.path.abspath(args.cwd or os.getcwd())
    tokens = list(args.tokens or [])
    if tokens and tokens[0] in ("ls", "list"):
        jobs = schedule.list_jobs(cwd)
        if not jobs:
            print("no scheduled prompts")
            return 0
        for j in jobs:
            target = j.get("action", "?")
            if j.get("action") == "input":
                target += f":{(j.get('delivery') or {}).get('kind', '?')}"
            elif j.get("action") == "hop" and j.get("target"):
                target += f":{j['target']}"
            elif j.get("action") == "fork" and j.get("fork_name"):
                target += f":{j['fork_name']}"
            prompt = (j.get("prompt") or "").replace("\n", " ")
            if len(prompt) > 64:
                prompt = prompt[:63] + "…"
            print(f"{j.get('id','?'):22} {j.get('status','?'):8} "
                  f"{schedule.format_due(float(j.get('due_at', 0))):19} {target:18} {prompt}")
        return 0
    try:
        due_at, prompt_tokens, source = _schedule_due(args, cwd, tokens)
        prompt = _join_prompt(prompt_tokens, args.prompt)
        id_hint = config.now_stamp().replace("_", "-")
        action, delivery, fork_name = _schedule_action(args, prompt, cwd, id_hint)
        job = schedule.new_job(
            cwd=cwd,
            due_at=due_at,
            prompt=prompt,
            action=action,
            delivery=delivery,
            target=args.to if args.hop else None,
            source=source,
            agent=getattr(args, "agent", None),
            fork_name=fork_name,
            terminal=args.terminal,
            yolo=getattr(args, "yolo", None),
        )
        # Keep the fork auto-name stable: use the real job id, not the pre-id hint.
        if action == "fork" and args.fork_name is None:
            job["fork_name"] = f"scheduled-{job['id']}"
        mode = action
        if action == "input":
            mode = f"same-session via {delivery['kind']}"
        elif action == "hop":
            mode = f"hop to {args.to or 'other tool'}"
        elif action == "fork":
            mode = f"fork {job['fork_name']}"
        if args.dry_run:
            print(f"[dry-run] would schedule {mode}")
            print(f"[dry-run] due {schedule.format_due(job['due_at'])}")
            print(f"[dry-run] prompt: {prompt}")
            return 0
        path = schedule.write_job(cwd, job)
        pid = schedule.spawn_runner(path)
        print(f"Scheduled {job['id']} for {schedule.format_due(job['due_at'])} ({mode}).")
        print(f"  job: {path}")
        print(f"  runner pid: {pid}")
        return 0
    except schedule.ScheduleError as e:
        _eprint(f"hop schedule: {e}")
        return 2


def cmd_status(args):
    """Show repo-scoped Claude/Codex sessions so the user can pick a harness quickly."""
    cwd = os.path.abspath(args.cwd or os.getcwd())
    refs = discover.list_sessions(cwd=cwd, tool=args.tool, limit=args.limit,
                                  with_limit_status=True, scan_cap=args.scan_cap)
    print(f"Repo: {cwd}")
    print(f"Terminal adapter: {terminals.detect().name}")
    if not refs:
        print("No Claude/Codex sessions found for this repo.")
        print("Try: hop list --limit 10")
        return 0

    now = time.time()
    print()
    print(f"{'':1} {'tool':6} {'session':10} {'last used':16} {'age':>5} "
          f"{'model':24} {'branch':14} {'limit':18} cwd")
    for idx, r in enumerate(refs):
        mark = "*" if idx == 0 else " "
        sid = r.session_id[:10] if r.session_id else "?"
        model = _clip(r.model or "?", 24)
        branch = _clip(r.git_branch or "?", 14)
        limit = _clip(_limit_label(r), 18)
        print(f"{mark} {r.tool:6} {sid:10} {_local_time_label(r.mtime):16} "
              f"{_age_label(now - r.mtime):>5} {model:24} {branch:14} "
              f"{limit:18} {_repo_rel_cwd(r.cwd, cwd)}")
        if args.paths:
            print(f"  path: {r.path}")

    chosen = refs[0]
    print()
    print(f"Newest repo session: {chosen.tool} {chosen.session_id[:10]} "
          f"({chosen.model or 'unknown model'})")
    print("Resume it in this terminal:")
    print("  hop resume")
    print("Resume a specific one:")
    print(f"  hop resume --tool {chosen.tool} --session {chosen.session_id[:10]}")
    print("Open it in a new terminal tab/window instead:")
    print("  hop resume --new")
    return 0


def cmd_resume(args):
    """Resume the newest repo session, regardless of whether it was Claude or Codex."""
    cwd = os.path.abspath(args.cwd or os.getcwd())
    tool = args.tool or args.source
    ref = _select_repo_session(cwd, tool=tool, session_id=args.session)
    if not ref:
        _eprint(f"No matching Claude/Codex session for {cwd}.")
        _eprint("Run `hop status` to inspect repo sessions, or pass --cwd/--tool/--session.")
        return 2

    argv = _resume_argv(ref.tool, ref, cwd, args)
    if not argv:
        _eprint(f"{ref.tool} binary not found on PATH.")
        return 2
    cmd = shlex.join(argv)
    if args.dry_run:
        mode = "in a new terminal" if args.new else "in this terminal"
        print(f"[dry-run] resume {ref.tool} session {ref.session_id[:10]} {mode} from {cwd}")
        if args.new:
            print(f"[dry-run] terminal adapter: {args.terminal or terminals.detect().name}")
        print(cmd)
        return 0

    if args.new:
        stamp = config.now_stamp()
        res = terminals.spawn(cmd, cwd, title=f"{ref.tool} resume", keep_open=True,
                              adapter_name=args.terminal, stamp=stamp)
        if res.ok:
            print(f"↩ Resumed {ref.tool} session {ref.session_id[:10]} "
                  f"in a new terminal (adapter={res.adapter}).")
        else:
            print(f"Resume command ready but auto-spawn unavailable ({res.adapter}).")
            print(res.detail)
            print(f"Run manually:\n  cd {shlex.quote(cwd)} && {cmd}")
        return 0 if res.ok else 1

    # Same-pane default: hop becomes the selected agent process.
    os.chdir(cwd)
    os.execv(argv[0], argv)
    return 0  # pragma: no cover


def cmd_list(args):
    cwd = os.path.abspath(args.cwd) if args.cwd else None
    refs = discover.list_sessions(cwd=cwd, tool=args.tool, limit=args.limit, with_limit_status=True)
    if not refs:
        print("No sessions found.")
        return 0
    now = time.time()
    for r in refs:
        age = now - r.mtime
        ago = f"{int(age//60)}m" if age < 3600 else (f"{int(age//3600)}h" if age < 86400 else f"{int(age//86400)}d")
        rl = ""
        if r.limit and r.limit.reached:
            rl = f"  ⛔ {r.limit.kind} limit"
        elif r.limit is not None and ratelimit.worst_pct(r.limit) >= config.CODEX_WARN_PCT:
            rl = f"  ⚠ {ratelimit.worst_pct(r.limit):.0f}% used"
        print(f"{r.tool:6} {r.session_id[:8]}  {ago:>4} ago  {os.path.basename(r.cwd) or r.cwd}{rl}")
    return 0


def cmd_export(args):
    cwd = os.path.abspath(args.cwd or os.getcwd())
    if args.session:
        # infer tool from the FILE itself (not cwd) to avoid wrong-parser empty handoffs
        t = args.source or _infer_tool_from_file(args.session) or "claude"
        ref = discover.SessionRef(tool=t, path=args.session, mtime=0)
    else:
        ref, t, _ = _resolve_source(cwd, args)
        if not ref:
            _eprint("No session found.")
            return 2
    session = parse_session(ref.path, t)
    if not session.messages:
        _eprint(f"⚠ Parsed 0 messages from {ref.path} as '{t}'. "
                f"Wrong tool? pass --source claude|codex. (Empty/corrupt file?)")
        return 2
    used, artifact, tok, note = _produce_artifact(
        session, args.strategy, args.budget, allow_llm=not args.no_llm, model=args.model)
    print(inject.build_message(artifact, t, args.next))
    if note:
        _eprint(note)
    _eprint(f"[{used}, {tok:,} tok]")
    return 0


def _add_common(p):
    p.add_argument("--cwd", help="repo directory (default: current)")
    p.add_argument("--strategy", default="auto", choices=["auto", "full", "dense", "extract", "hybrid"])
    p.add_argument("--budget", type=int, default=config.DEFAULT_BUDGET_TOKENS)
    p.add_argument("--model", default=None, help="model for target/distiller")
    p.add_argument("--terminal", default=None, help="force terminal adapter")
    p.add_argument("--no-llm", action="store_true", help="never call an LLM (deterministic only)")
    p.add_argument("--next", default=None, help="explicit next-step hint for the successor")
    p.add_argument("--dry-run", action="store_true")


def _add_yolo(p):
    # tri-state: --yolo / --no-yolo override; else HOP_YOLO env; else default OFF.
    p.add_argument("--yolo", dest="yolo", action="store_true", default=None,
                   help="spawn the agent with permission prompts bypassed (default: off; HOP_YOLO=1 enables)")
    p.add_argument("--no-yolo", dest="yolo", action="store_false",
                   help="keep normal permission prompts in the spawned session")


def _add_agent_choice(p):
    # which agent to launch (fork/spawn). --source is kept as a back-compat alias.
    p.add_argument("--agent", dest="agent", choices=config.VALID_TOOLS,
                   help="which agent to launch (claude|codex)")
    p.add_argument("--claude", dest="agent", action="store_const", const="claude",
                   help="launch Claude (alias for --agent claude)")
    p.add_argument("--codex", dest="agent", action="store_const", const="codex",
                   help="launch Codex (alias for --agent codex)")


def build_parser():
    ap = argparse.ArgumentParser(prog="hop", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd")

    # default switch flags live on the top parser too (so bare `hop` works)
    _add_common(ap); _add_yolo(ap)
    ap.add_argument("--source", choices=config.VALID_TOOLS)
    ap.add_argument("--session", help="pick a specific source session by id-prefix (disambiguate multiple)")
    ap.add_argument("--no-spawn", action="store_true", help="don't open a tab; write/print the handoff")
    ap.add_argument("--print-artifact", action="store_true", help="with --no-spawn, print instead of writing")

    to = sub.add_parser("to", help="switch to a specific tool")
    to.add_argument("target", choices=config.VALID_TOOLS)
    _add_common(to); _add_yolo(to)
    to.add_argument("--source", choices=config.VALID_TOOLS)
    to.add_argument("--session", help="pick a specific source session by id-prefix (disambiguate multiple)")
    to.add_argument("--no-spawn", action="store_true")
    to.add_argument("--print-artifact", action="store_true")

    fk = sub.add_parser("fork", help="fork the session/repo into a new tab (or manage forks)")
    fk.add_argument("tokens", nargs="*",
                    help="(empty)=session fork · <name>=isolated repo fork · ls | path <n> | merge <n> | trash <n>")
    fk.add_argument("--cwd"); fk.add_argument("--source", choices=config.VALID_TOOLS)
    fk.add_argument("--terminal", default=None); fk.add_argument("--dry-run", action="store_true")
    fk.add_argument("--worktree", action="store_true", help="git worktree instead of APFS clone")
    fk.add_argument("--force", action="store_true", help="force-trash a dirty worktree fork")
    fk.add_argument("--no-spawn", action="store_true", help="don't open a tab; print the command")
    fk.add_argument("--next", default=None, help="initial prompt/focus for the forked session")
    _add_yolo(fk); _add_agent_choice(fk)

    sp = sub.add_parser("spawn", help="fresh worktree-aware session in a new isolated fork + tab")
    sp.add_argument("name")
    sp.add_argument("--cwd"); sp.add_argument("--source", choices=config.VALID_TOOLS)
    sp.add_argument("--terminal", default=None); sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--worktree", action="store_true", help="git worktree instead of APFS clone")
    sp.add_argument("--no-spawn", action="store_true", help="don't open a tab; print the command")
    sp.add_argument("--next", default=None, help="explicit focus for the new session")
    _add_yolo(sp); _add_agent_choice(sp)

    sc = sub.add_parser("schedule", help="queue a delayed prompt for this session")
    sc.add_argument("tokens", nargs="*", help="<delay> <prompt...> or `ls`")
    sc.add_argument("--cwd")
    sc.add_argument("--dry-run", action="store_true")
    sc.add_argument("--prompt", help="prompt text (alternative to trailing words)")
    sc.add_argument("--delivery", choices=["auto", "cmux", "tmux", "ghostty"], default="auto",
                    help="same-session input backend (default: auto)")
    sc.add_argument("--hop", action="store_true",
                    help="at fire time run hop with --next (opens the normal handoff target)")
    sc.add_argument("--to", choices=config.VALID_TOOLS,
                    help="with --hop, force the target tool")
    sc.add_argument("--fork", action="store_true",
                    help="at fire time create an isolated fork and start it with --next")
    sc.add_argument("--fork-name", help="with --fork, choose the fork name (default: scheduled-<id>)")
    sc.add_argument("--at-reset", action="store_true",
                    help="schedule for the current session's machine-readable reset time")
    sc.add_argument("--after-reset", default="0s",
                    help="extra delay after --at-reset, e.g. 5m")
    sc.add_argument("--source", choices=config.VALID_TOOLS,
                    help="source tool for --at-reset / --hop handoff selection")
    sc.add_argument("--terminal", default=None,
                    help="terminal adapter for scheduled --hop/--fork")
    _add_yolo(sc); _add_agent_choice(sc)

    st = sub.add_parser("status", help="show sessions for this repo")
    st.add_argument("--cwd", help="repo directory (default: current)")
    st.add_argument("--tool", choices=config.VALID_TOOLS)
    st.add_argument("--limit", type=int, default=8)
    st.add_argument("--scan-cap", type=int, default=800,
                    help="max newest transcript files to peek while finding repo matches")
    st.add_argument("--paths", action="store_true", help="show transcript file paths")

    rs = sub.add_parser("resume", help="resume the newest session for this repo")
    rs.add_argument("--cwd", help="repo directory (default: current)")
    rs.add_argument("--tool", choices=config.VALID_TOOLS,
                    help="only consider this tool's sessions")
    rs.add_argument("--source", choices=config.VALID_TOOLS,
                    help="alias for --tool")
    rs.add_argument("--session", help="pick a specific session by id/path prefix")
    rs.add_argument("--next", default=None, help="prompt to send immediately after resuming")
    rs.add_argument("--new", action="store_true",
                    help="open the resumed session in a new terminal tab/window instead of execing here")
    rs.add_argument("--terminal", default=None,
                    help="force terminal adapter for --new (e.g. tmux)")
    rs.add_argument("--fork-session", action="store_true",
                    help="Claude only: resume by forking into a new Claude session id")
    rs.add_argument("--dry-run", action="store_true")
    _add_yolo(rs)

    ls = sub.add_parser("list", help="list recent sessions")
    ls.add_argument("--cwd"); ls.add_argument("--tool", choices=config.VALID_TOOLS)
    ls.add_argument("--limit", type=int, default=15)

    ex = sub.add_parser("export", help="print the handoff artifact")
    _add_common(ex)
    ex.add_argument("--source", choices=config.VALID_TOOLS)
    ex.add_argument("--session", help="explicit session file path")
    return ap


def main(argv=None):
    ap = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # shorthand: `hop claude` / `hop codex` == `hop to claude` / `hop to codex`
    if argv and argv[0] in ("claude", "codex"):
        argv.insert(0, "to")
    args = ap.parse_args(argv)
    if args.cmd == "to":
        args.target = args.target
        return cmd_switch(args)
    if args.cmd == "fork":
        return cmd_fork(args)
    if args.cmd == "spawn":
        return cmd_spawn(args)
    if args.cmd == "schedule":
        return cmd_schedule(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "resume":
        return cmd_resume(args)
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "export":
        return cmd_export(args)
    # bare `hop` → switch to the other tool
    args.target = None
    return cmd_switch(args)


if __name__ == "__main__":
    sys.exit(main())
