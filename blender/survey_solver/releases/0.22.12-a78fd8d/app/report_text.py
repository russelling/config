"""What the shot window says of a run, as text (no Qt): the stages' bars, the verdict, the summary and the report."""
import os

VERDICT = {"done": "Done", "look": "Done, look at these", "next": "Next steps", "failed": "Failed"}


def clock(seconds):
    seconds = int(seconds or 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


def bar(share, width=18):
    k = round(max(0.0, min(1.0, share)) * width)
    return "█" * k + "░" * (width - k)


def stage_lines(run):
    if run is None:
        return "no run yet"
    out = []
    for name in run.engine.workspace.STAGES:
        st = run.view.stages.get(name, {})
        state = st.get("state")
        if state == "running" and st.get("total"):
            share = st.get("count", 0) / st["total"]
            out.append(f"{name:<7} {bar(share)} {st.get('count', 0)}/{st['total']}")
        elif state == "done":
            out.append(f"{name:<7} {bar(1)} {st.get('status', 'done')}")
        elif state:
            out.append(f"{name:<7} {bar(0)} {state}")
        else:
            out.append(f"{name:<7} {'·' * 18}")
    if run.state == "running" and run.cancel_at is not None:
        out.append("cancelling…")
    return "\n".join(out)


def verdict_text(run):
    if run is None:
        return ""
    if run.state == "running":
        return "> solving…"
    rep = run.report or {}
    if run.state != "done":
        return f"> {run.state.capitalize()}"
    return "> " + VERDICT.get(rep.get("verdict"), rep.get("verdict") or "")


def summary_lines(run):
    if run is None or run.state == "running":
        return []
    rep = run.report or {}
    if run.state != "done":
        return [rep.get("reason") or run.state]
    out = report_lines(rep)[:6]
    for step in rep.get("next_steps") or []:
        out.append(f"› {step['text']}")
    for b in rep.get("bumps") or []:
        if b.get("action") == "kept":
            where = b.get("where") or [0, 0]
            out.append(f"› {b['from']}–{b['to']}: check these on the plate: the spots call for a jump (a smooth "
                       f"camera fits {b['cost_px']:.1f} px worse; the spots favouring it sit round {where[0]:.0%}, "
                       f"{where[1]:.0%} of the plate). If the plate is smooth there, add a lineup at it.")
    return out


def report_lines(rep):
    """The report as name= value lines, as the mockup has them."""
    if not rep:
        return ["The report is written when the run ends."]
    if rep.get("state") != "done":
        return [f"state= {rep.get('state')}", f"reason= {rep.get('reason')}"]
    frames = rep.get("frames") or [0, 0]
    total = frames[1] - frames[0] + 1
    flags = rep.get("flags") or []
    bumps = rep.get("bumps") or []
    patched = [b for b in bumps if b.get("action") == "patched"]
    d = rep.get("spots_to_lidar_m")
    out = [f"solved= {rep.get('solved')}/{total}, {frames[0]}–{frames[1]}",
           f"over_limit= {sum(f.get('kind', 'px' if 'px' in f['why'] else '') == 'px' for f in flags)}/{total}" if flags
           else f"flagged= 0/{total}",
           f"spots_to_lidar= {d * 100:.1f} cm" if isinstance(d, float) and d == d else "spots_to_lidar= ?",
           f"jitter= {rep['jitter_mm']:.2f} mm, {rep['jitter_deg']:.3f}°/frame" if rep.get("jitter_mm") is not None
           else "jitter= ?",
           f"bumps= {len(bumps)} found, {len(patched)} patched"
           + (f" (≤{max(b['moved_cm'] or 0 for b in patched):.1f} cm)" if patched else ""),
           f"time= {clock(rep.get('seconds'))}"]
    if rep.get("solve_file"):
        out.append(f"wrote= {os.path.basename(rep['solve_file'])}")
    return out
