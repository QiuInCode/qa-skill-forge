#!/usr/bin/env python3
"""Optional Game Test Port (GTP v1) standalone module (Python >= 3.8, stdlib only, DESIGN.md §13.1)."""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import selectors
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def wilson_ci95(successes: int, total: int) -> Tuple[float, float]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 1.0)
    z = 1.959963984540054
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
    return (round(max(0.0, center - margin), 6), round(min(1.0, center + margin), 6))


class GTPClient:
    """Line-delimited JSONL stdio client with real non-blocking deadline timeout & reaping."""

    def __init__(self, adapter_cmd: str, cwd: Path) -> None:
        self.proc = subprocess.Popen(
            shlex.split(adapter_cmd),
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._buf = bytearray()
        if self.proc.stdin is not None:
            try:
                os.set_blocking(self.proc.stdin.fileno(), False)
            except Exception:
                pass

    def _write_all_with_deadline(self, payload: bytes, deadline: Optional[float]) -> None:
        assert self.proc.stdin is not None
        stdin_fd = self.proc.stdin.fileno()
        try:
            os.set_blocking(stdin_fd, False)
        except Exception:
            pass
        view = memoryview(payload)
        written = 0
        while written < len(view):
            timeout: Optional[float] = None
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    self.close(force_kill=True, deadline=deadline)
                    raise TimeoutError("GTP adapter write timed out")
                timeout = rem

            sel = selectors.DefaultSelector()
            try:
                sel.register(stdin_fd, selectors.EVENT_WRITE)
                events = sel.select(timeout=timeout)
            finally:
                sel.close()

            if not events:
                self.close(force_kill=True, deadline=deadline)
                raise TimeoutError("GTP adapter write timed out")

            try:
                n = os.write(stdin_fd, view[written:])
            except BlockingIOError:
                continue
            except (BrokenPipeError, OSError) as exc:
                err = self._terminate_and_drain_stderr(force_kill=True, deadline=deadline)
                raise RuntimeError(f"GTP adapter closed stdin unexpectedly: {err[:200]}") from exc
            if n <= 0:
                err = self._terminate_and_drain_stderr(force_kill=True, deadline=deadline)
                raise RuntimeError(f"GTP adapter closed stdin unexpectedly: {err[:200]}")
            written += n

    def call(self, req: Dict[str, Any], *, deadline: Optional[float] = None) -> Dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        if deadline is not None and time.monotonic() >= deadline:
            self.close(force_kill=True, deadline=deadline)
            raise TimeoutError("GTP adapter deadline exceeded before request")

        payload = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
        self._write_all_with_deadline(payload, deadline)

        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            timeout: Optional[float] = None
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    self.close(force_kill=True, deadline=deadline)
                    raise TimeoutError("GTP adapter read timed out")
                timeout = rem

            sel = selectors.DefaultSelector()
            try:
                sel.register(fd, selectors.EVENT_READ)
                events = sel.select(timeout=timeout)
            finally:
                sel.close()

            if not events:
                self.close(force_kill=True, deadline=deadline)
                raise TimeoutError("GTP adapter read timed out")

            chunk = os.read(fd, 4096)
            if not chunk:
                # Reap adapter FIRST within bounded time, then non-blocking drain stderr diagnostics
                err = self._terminate_and_drain_stderr(force_kill=True, deadline=deadline)
                raise RuntimeError(f"GTP adapter closed unexpectedly: {err[:200]}")
            self._buf.extend(chunk)

        nl_idx = self._buf.index(b"\n")
        raw_line = bytes(self._buf[:nl_idx])
        del self._buf[: nl_idx + 1]
        return json.loads(raw_line.decode("utf-8"))

    def _drain_stderr_nonblocking(self, max_bytes: int = 4096) -> str:
        """Read currently buffered stderr bytes without ever blocking on open child/grandchild pipes."""
        if not self.proc.stderr or self.proc.stderr.closed:
            return ""
        buf = bytearray()
        try:
            efd = self.proc.stderr.fileno()
            while len(buf) < max_bytes:
                sel = selectors.DefaultSelector()
                try:
                    sel.register(efd, selectors.EVENT_READ)
                    ready = sel.select(timeout=0.0)
                finally:
                    sel.close()
                if not ready:
                    break
                part = os.read(efd, max_bytes - len(buf))
                if not part:
                    break
                buf.extend(part)
        except Exception:
            pass
        return buf.decode("utf-8", "replace")

    def _terminate_and_drain_stderr(self, *, force_kill: bool = True, deadline: Optional[float] = None) -> str:
        """Bounded terminate/kill + reap BEFORE reading stderr, then close all pipes."""
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass

        wait_budget = 0.15
        if deadline is not None:
            wait_budget = max(0.02, min(0.15, deadline - time.monotonic()))

        try:
            if self.proc.poll() is None:
                if force_kill:
                    self.proc.kill()
                else:
                    self.proc.terminate()
                try:
                    self.proc.wait(timeout=wait_budget)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    try:
                        self.proc.wait(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        pass
            else:
                try:
                    self.proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    pass
        except Exception:
            try:
                self.proc.kill()
                self.proc.wait(timeout=0.1)
            except Exception:
                pass

        err = self._drain_stderr_nonblocking()
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream and not stream.closed:
                try:
                    stream.close()
                except Exception:
                    pass
        return err

    def close(self, *, force_kill: bool = False, deadline: Optional[float] = None) -> None:
        self._terminate_and_drain_stderr(force_kill=force_kill, deadline=deadline)


def gtp_solve(
    adapter_cmd: str,
    cwd: Path,
    *,
    seed: int = 42,
    config: Optional[Dict[str, Any]] = None,
    max_nodes: int = 5000,
    max_depth: int = 40,
    timeout_s: float = 30.0,
) -> Dict[str, Any]:
    """Solve via GTP strictly honoring DESIGN.md §13.1.3 solvability & real deadline boundaries."""
    deadline = time.monotonic() + max(0.001, float(timeout_s))
    client = GTPClient(adapter_cmd, cwd)
    nodes = 0
    dead_ends = 0
    try:
        hello = client.call({"op": "hello"}, deadline=deadline)
        deterministic = bool(hello.get("deterministic", False))
        caps = set(hello.get("caps", []))
        has_state_key = "state_key" in caps
        cfg = config or {}

        r0 = client.call({"op": "reset", "seed": seed, "config": cfg}, deadline=deadline)
        if r0.get("outcome") == "win":
            return {"status": "solvable", "bound_kind": "exact_shortest", "solution": [], "length": 0, "nodes_expanded": 1, "dead_ends": 0}

        unit_cost = True
        cap_hit = False

        if deterministic and has_state_key:
            start_key = r0.get("state_key")
            visited = {start_key} if start_key is not None else set()
            can_save_load = ("save" in caps and "load" in caps)
            start_blob = client.call({"op": "save"}, deadline=deadline).get("blob") if can_save_load else None
            queue: collections.deque = collections.deque([([], start_blob)])

            while queue:
                if nodes >= max_nodes or time.monotonic() >= deadline:
                    cap_hit = True
                    break
                path, blob = queue.popleft()
                if len(path) >= max_depth:
                    cap_hit = True
                    continue

                if blob is not None:
                    client.call({"op": "load", "blob": blob}, deadline=deadline)
                else:
                    client.call({"op": "reset", "seed": seed, "config": cfg}, deadline=deadline)
                    for act in path:
                        client.call({"op": "step", "action": act}, deadline=deadline)

                actions = client.call({"op": "actions"}, deadline=deadline).get("actions", [])
                nodes += 1
                if not actions:
                    dead_ends += 1
                    continue

                for aobj in actions:
                    aid = aobj["id"] if isinstance(aobj, dict) else str(aobj)
                    cost = float(aobj.get("cost", 1)) if isinstance(aobj, dict) else 1.0
                    if cost != 1.0:
                        unit_cost = False
                    if blob is not None:
                        client.call({"op": "load", "blob": blob}, deadline=deadline)
                    else:
                        client.call({"op": "reset", "seed": seed, "config": cfg}, deadline=deadline)
                        for prev in path:
                            client.call({"op": "step", "action": prev}, deadline=deadline)
                    step_r = client.call({"op": "step", "action": aid}, deadline=deadline)
                    new_path = path + [aid]
                    outcome = step_r.get("outcome", "ongoing")
                    if outcome == "win":
                        return {
                            "status": "solvable",
                            "bound_kind": "exact_shortest" if unit_cost else "upper_bound",
                            "solution": new_path,
                            "length": len(new_path),
                            "nodes_expanded": nodes,
                            "dead_ends": dead_ends,
                        }
                    if outcome in ("lose", "draw") or step_r.get("terminal"):
                        continue
                    skey = step_r.get("state_key")
                    if skey is not None and skey in visited:
                        continue
                    if skey is not None:
                        visited.add(skey)
                    child_blob = client.call({"op": "save"}, deadline=deadline).get("blob") if can_save_load else None
                    queue.append((new_path, child_blob))

            if not cap_hit and not queue:
                return {"status": "unsolvable", "bound_kind": "exhaustive", "solution": None, "length": None, "nodes_expanded": nodes, "dead_ends": dead_ends}
            return {"status": "unknown", "reason": "search_cap_reached", "solution": None, "length": None, "nodes_expanded": nodes, "dead_ends": dead_ends}

        # Fallback bounded replay: NEVER declares exact_shortest or unsolvable!
        rng = random.Random(seed)
        for _ in range(min(200, max_nodes)):
            if time.monotonic() >= deadline:
                break
            client.call({"op": "reset", "seed": seed, "config": cfg}, deadline=deadline)
            path = []
            for _step in range(max_depth):
                acts = client.call({"op": "actions"}, deadline=deadline).get("actions", [])
                nodes += 1
                if not acts:
                    dead_ends += 1
                    break
                aobj = rng.choice(acts)
                aid = aobj["id"] if isinstance(aobj, dict) else str(aobj)
                sr = client.call({"op": "step", "action": aid}, deadline=deadline)
                path.append(aid)
                if sr.get("outcome") == "win":
                    return {"status": "solvable", "bound_kind": "upper_bound", "solution": path, "length": len(path), "nodes_expanded": nodes, "dead_ends": dead_ends}
                if sr.get("outcome") in ("lose", "draw") or sr.get("terminal"):
                    break
        return {"status": "unknown", "reason": "nondeterministic_or_no_state_key", "solution": None, "length": None, "nodes_expanded": nodes, "dead_ends": dead_ends}
    except TimeoutError:
        return {"status": "unknown", "reason": "timeout", "solution": None, "length": None, "nodes_expanded": nodes, "dead_ends": dead_ends}
    finally:
        client.close()


def gtp_sim(
    adapter_cmd: str,
    cwd: Path,
    *,
    persona: str = "random",
    runs: int = 40,
    max_steps: int = 200,
    base_seed: int = 1,
    config: Optional[Dict[str, Any]] = None,
    threshold_op: Optional[str] = None,
    threshold_val: Optional[float] = None,
    timeout_s: float = 60.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(0.001, float(timeout_s))
    client = GTPClient(adapter_cmd, cwd)
    wins = 0
    dead_ends = 0
    timed_out = False
    completed_runs = 0
    total_steps: List[int] = []
    event_counts: Dict[str, int] = collections.Counter()
    try:
        client.call({"op": "hello"}, deadline=deadline)
        for i in range(runs):
            seed = base_seed + i
            rng = random.Random(seed)
            r = client.call({"op": "reset", "seed": seed, "config": config or {}}, deadline=deadline)
            outcome = r.get("outcome", "ongoing")
            steps = 0
            while outcome == "ongoing" and steps < max_steps:
                acts = client.call({"op": "actions"}, deadline=deadline).get("actions", [])
                if not acts:
                    dead_ends += 1
                    break
                if persona == "greedy" and isinstance(acts[0], dict):
                    chosen = sorted(acts, key=lambda a: float(a.get("cost", 1)))[0]
                else:
                    chosen = rng.choice(acts)
                aid = chosen["id"] if isinstance(chosen, dict) else str(chosen)
                sr = client.call({"op": "step", "action": aid}, deadline=deadline)
                steps += 1
                for ev in sr.get("events", []) or []:
                    event_counts[str(ev)] += 1
                outcome = sr.get("outcome", "ongoing")
            completed_runs += 1
            if outcome == "win":
                wins += 1
            total_steps.append(steps)
    except TimeoutError:
        timed_out = True
    finally:
        client.close()

    denom = max(1, completed_runs)
    win_rate = round(wins / denom, 6)
    ci_lo, ci_hi = wilson_ci95(wins, completed_runs)
    verdict = "timeout" if timed_out else "no_threshold"
    if not timed_out and threshold_op and threshold_val is not None:
        tv = float(threshold_val)
        if threshold_op == ">=":
            verdict = "pass" if ci_lo >= tv else ("violation" if ci_hi < tv else "uncertain")
        elif threshold_op == "<=":
            verdict = "pass" if ci_hi <= tv else ("violation" if ci_lo > tv else "uncertain")
        elif threshold_op == "==":
            verdict = "pass" if (ci_lo <= tv <= ci_hi and (ci_hi - ci_lo) <= 0.1) else ("violation" if (tv < ci_lo or tv > ci_hi) else "uncertain")
    return {
        "persona": persona,
        "runs": completed_runs,
        "requested_runs": runs,
        "timed_out": timed_out,
        "wins": wins,
        "win_rate": win_rate,
        "wilson_ci95": [ci_lo, ci_hi],
        "dead_ends": dead_ends,
        "avg_steps": round(sum(total_steps) / max(1, len(total_steps)), 2),
        "event_counts": dict(event_counts),
        "threshold_verdict": verdict,
    }


def gtp_run_script(adapter_cmd: str, cwd: Path, script_path: Path, *, timeout_s: float = 30.0) -> Dict[str, Any]:
    deadline = time.monotonic() + max(0.001, float(timeout_s))
    client = GTPClient(adapter_cmd, cwd)
    transcript: List[Dict[str, Any]] = []
    try:
        for line in script_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            req = json.loads(s)
            transcript.append({"req": req, "resp": client.call(req, deadline=deadline)})
    except TimeoutError:
        return {"ok": False, "reason": "timeout", "steps": len(transcript), "transcript": transcript}
    finally:
        client.close()
    return {"ok": True, "steps": len(transcript), "transcript": transcript}


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="qsf_gtp.py", description="qa-skill-forge Game Test Port CLI")
    sub = p.add_subparsers(dest="action", required=True)
    p_r = sub.add_parser("run")
    p_r.add_argument("--adapter", required=True)
    p_r.add_argument("--script", required=True)
    p_r.add_argument("--timeout", type=float, default=30.0)
    p_s = sub.add_parser("solve")
    p_s.add_argument("--adapter", required=True)
    p_s.add_argument("--seed", type=int, default=42)
    p_s.add_argument("--max-nodes", type=int, default=5000)
    p_s.add_argument("--max-depth", type=int, default=40)
    p_s.add_argument("--timeout", type=float, default=30.0)
    p_m = sub.add_parser("sim")
    p_m.add_argument("--adapter", required=True)
    p_m.add_argument("--persona", choices=["random", "greedy"], default="random")
    p_m.add_argument("--runs", type=int, default=40)
    p_m.add_argument("--max-steps", type=int, default=200)
    p_m.add_argument("--seed", type=int, default=1)
    p_m.add_argument("--timeout", type=float, default=60.0)
    p_m.add_argument("--threshold-op", choices=[">=", "<=", "=="], default=None)
    p_m.add_argument("--threshold-val", type=float, default=None)
    args = p.parse_args(argv)
    cwd = Path.cwd().resolve()
    if args.action == "run":
        res = gtp_run_script(args.adapter, cwd, Path(args.script), timeout_s=args.timeout)
    elif args.action == "solve":
        res = gtp_solve(args.adapter, cwd, seed=args.seed, max_nodes=args.max_nodes, max_depth=args.max_depth, timeout_s=args.timeout)
    else:
        res = gtp_sim(args.adapter, cwd, persona=args.persona, runs=args.runs, max_steps=args.max_steps, base_seed=args.seed, threshold_op=args.threshold_op, threshold_val=args.threshold_val, timeout_s=args.timeout)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
