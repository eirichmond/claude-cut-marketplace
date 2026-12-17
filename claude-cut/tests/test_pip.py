"""The picture-in-picture workflow: pause markers on the VO prompter, holds
that stretch a VO segment to its screencast's real length, and the PiP lane
in assemble. Run on the mini chain with synthetic recordings."""
import json
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from assemble import AssembleError, pip_position, vo_pieces
from conform import share_out
from conftest import run_conform, run_script, synthetic_cut
from validate import validate_file

FPS = 25


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def rt(s):
    return Fraction(s.rstrip("s") or 0)


def add_pauses(body):
    for s in body["segments"]:
        if s["id"] == "b03a":
            s["pauses"] = [{"after": 5, "note": "wait for the page to load"}]


# --- the pieces that need no footage ----------------------------------------------

def test_share_out_keeps_every_frame():
    assert share_out(10, [1, 1, 1]) == [3, 3, 4]
    assert share_out(100, [3, 1]) == [75, 25]
    assert sum(share_out(7, [1, 2, 4])) == 7


def test_pip_position_corners():
    # 16:9 frame is 100 high and 177.78 wide; a 0.25 picture with a 3% margin
    x, y = map(float, pip_position("br", 0.25, 0.03, 1920, 1080).split())
    assert x == pytest.approx(88.889 * 0.75 - 3, abs=0.01)
    assert y == pytest.approx(-(50 * 0.75 - 3), abs=0.01)
    tl = pip_position("tl", 0.25, 0.03, 1920, 1080).split()
    assert float(tl[0]) < 0 < float(tl[1])


def seg(tl, ranges, holds=None):
    return {"id": "b05", "tl": tl, "source": {"ranges": ranges},
            **({"holds": holds} if holds else {})}


def frames(t):
    return round(t * FPS)


def test_vo_pieces_without_holds_is_one_clip_per_range():
    s = seg([100, 200], [[1.0, 3.0], [5.0, 7.0]])
    assert vo_pieces(s, frames) == [(100, 50, 25), (150, 50, 125)]


def test_vo_pieces_split_at_a_hold_and_skip_it():
    # 4s of speech, a 3s hold after the first 1.5s, then 2.5s more
    s = seg([0, 175], [[2.0, 6.0]], [{"at": 37, "frames": 75, "after": 5}])
    assert vo_pieces(s, frames) == [(0, 37, 50), (112, 63, 87)]


def test_vo_pieces_hold_at_the_end():
    s = seg([0, 150], [[0.0, 4.0]], [{"at": 100, "frames": 50, "after": 8}])
    assert vo_pieces(s, frames) == [(0, 100, 0)]


def test_vo_pieces_refuse_a_length_mismatch():
    with pytest.raises(AssembleError):
        vo_pieces(seg([0, 120], [[0.0, 4.0]]), frames)


# --- director, prompter, validation -----------------------------------------------

def test_pause_heading_on_the_prompter(chain):
    chain.build(d_mutate=add_pauses)
    r = run_script("build_prompters.py", chain.director)
    assert r.returncode == 0, r.stdout
    vo = (chain.dir / "vo.prompter.md").read_text()
    lines = vo.splitlines()
    i = lines.index("### PAUSE: wait for the page to load")
    assert lines[i - 2].startswith("Open the") or lines[i - 2]
    assert lines[i + 2]                      # speech carries on after it
    assert validate_file(chain.dir / "prompter.map.json") == ("prompter-map", [])


def test_prompter_without_pauses_is_unchanged(chain):
    chain.build()
    run_script("build_prompters.py", chain.director)
    assert "PAUSE" not in (chain.dir / "vo.prompter.md").read_text()


@pytest.mark.parametrize("mutate,msg", [
    (lambda b: b["segments"][0].update(pauses=[{"after": 1, "note": "x"}]),
     "only belong on voiceover"),
    (lambda b: b["segments"][2].update(pauses=[{"after": 8, "note": "x"}]),
     "outside the segment"),
    (lambda b: b["segments"][2].update(
        pauses=[{"after": 5, "note": "x"}, {"after": 5, "note": "y"}]),
     "two pauses"),
])
def test_bad_pauses_are_refused(chain, mutate, msg):
    chain.write_script().write_paper_edit().write_director(mutate)
    kind, errs = validate_file(chain.director)
    assert any(msg in e for e in errs), errs


# --- conform and assemble, end to end -----------------------------------------------

@pytest.fixture(scope="module")
def pip(tmp_path_factory):
    from conftest import Chain
    d = tmp_path_factory.mktemp("pip")
    chain = Chain(d)
    chain.build(d_mutate=add_pauses)
    assert run_script("build_prompters.py", chain.director).returncode == 0
    synthetic_cut(d, d / "cut", fluff_every=6)
    vo_len = json.loads((d / "cut" / "vo" / "transcript.json").read_text())["duration"]
    # a camera file of the VO: picture and sound, as the presenter films it
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=25:d={vo_len}",
           "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={vo_len}",
           "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
           "-shortest", d / "vo.mp4")
    # screencasts: b03.sr1 runs long, b03.sr2 is shorter than its voiceover
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=30",
           "-c:v", "libx264", "-preset", "ultrafast", d / "long.mp4")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=1",
           "-c:v", "libx264", "-preset", "ultrafast", d / "short.mp4")
    (d / "shoot.json").write_text(json.dumps({
        "schema": "claude-cut/shoot@1",
        "th": {"aroll": "cut/aroll.mp4"},
        "vo": {"audio": "vo.mp4", "video": "vo.mp4"},
        "assets": {"b03.sr1": "long.mp4", "b03.sr2": "short.mp4"}}))
    plan = d / "plan.resolved.json"
    r = run_conform(chain.director, d / "prompter.map.json", d / "cut", plan,
                    "--pip", "--shoot", d / "shoot.json")
    assert r.returncode == 0, r.stdout
    return {"dir": d, "plan": json.loads(plan.read_text()), "path": plan,
            "stdout": r.stdout}


def test_plan_with_holds_validates(pip):
    assert validate_file(pip["path"]) == ("plan-resolved", [])


def test_the_long_screencast_stretches_its_segment(pip):
    segs = {s["id"]: s for s in pip["plan"]["segments"]}
    a = segs["b03a"]
    assert a["tl"][1] - a["tl"][0] == 30 * FPS      # the screencast's length
    (h,) = a["holds"]
    assert h["after"] == 5                          # at the director's pause
    speech = sum(frames(e) - frames(s) for s, e in a["source"]["ranges"])
    assert h["frames"] == 30 * FPS - speech
    assert a["tl"][0] < h["at"] < a["tl"][1]


def test_a_screencast_shorter_than_the_voiceover_adds_nothing(pip):
    b = {s["id"]: s for s in pip["plan"]["segments"]}["b03b"]
    assert "holds" not in b
    assert any("picture runs out" in w for w in pip["plan"]["warnings"])


def test_hold_marker_and_timeline_tiles(pip):
    p = pip["plan"]
    assert any(m["name"].startswith("HOLD b03a") for m in p["markers"])
    segs = p["segments"]
    for x, y in zip(segs, segs[1:]):
        assert x["tl"][1] <= y["tl"][0]


def test_conform_pip_needs_shoot(pip):
    d = pip["dir"]
    r = run_conform(d / "mini.director.json", d / "prompter.map.json",
                    d / "cut", d / "x.json", "--pip")
    assert r.returncode != 0 and "--pip needs --shoot" in r.stdout


def test_assemble_places_the_pip_in_the_speech_only(pip):
    d = pip["dir"]
    out = d / "mini_assembled.fcpxml"
    r = run_script("assemble.py", "--plan", pip["path"], "--shoot",
                   d / "shoot.json", "-o", out, "--pip", "--no-graphics")
    assert r.returncode == 0, r.stderr + r.stdout
    root = ET.parse(out).getroot()
    clips = [c for c in root.iter("asset-clip")]
    pips = [c for c in clips if c.get("lane") == "3"]
    vos = [c for c in clips if c.get("lane") == "-1"]
    assert pips and len(pips) == len(vos)
    seg = {s["id"]: s for s in pip["plan"]["segments"]}["b03a"]
    (h,) = seg["holds"]
    # no corner picture and no voiceover inside the hold
    gap = (h["at"], h["at"] + h["frames"])

    def span(c):
        spine_el = next(p for p in root.iter() if c in list(p))
        off = rt(spine_el.get("offset")) + (rt(c.get("offset")) - rt(spine_el.get("start")))
        return round(off * FPS), round((off + rt(c.get("duration"))) * FPS)

    for c in pips + vos:
        a, b = span(c)
        assert b <= gap[0] or a >= gap[1] or not (seg["tl"][0] <= a < seg["tl"][1])
    # the corner picture is scaled, placed and faded
    c = pips[0]
    assert c.get("srcEnable") == "video"
    assert c.find("adjust-transform") is not None
    assert len(c.findall("adjust-blend/param/keyframeAnimation/keyframe")) == 4


def test_assemble_pip_refuses_an_audio_only_voiceover(pip, tmp_path):
    d = pip["dir"]
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=60", d / "vo_only.wav")
    shoot = json.loads((d / "shoot.json").read_text())
    shoot["vo"] = {"audio": "vo_only.wav"}
    (d / "shoot_audio.json").write_text(json.dumps(shoot))
    r = run_script("assemble.py", "--plan", pip["path"], "--shoot",
                   d / "shoot_audio.json", "-o", d / "x_assembled.fcpxml",
                   "--pip", "--no-graphics")
    assert r.returncode != 0
    assert "needs the voiceover as a video" in r.stderr + r.stdout
