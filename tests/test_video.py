"""Video playback: who decides when a video slide is over.

The rule these tests pin down is that the *player* ends a video slide, never the
slideshow clock.  A video runs for as long as it plays -- its own length, not
the interval a still picture gets -- and it only starts once it has finished
fading in.
"""

import time
import types

import pytest

from picframe3.media import video as video_module

# ---------------------------------------------------------------------------
# A GStreamer stand-in.  Only the handful of entry points VideoPlayer touches.
# ---------------------------------------------------------------------------

class FakeBus:
    def __init__(self):
        self.queue = []

    def post_eos(self):
        self.queue.append(types.SimpleNamespace(type=FakeGst.MessageType.EOS))

    def pop_filtered(self, mask):
        return self.queue.pop(0) if self.queue else None


class FakeAppsink:
    def emit(self, name, *args):
        return None                     # no frames: these tests are about timing


class FakeBin:
    def __init__(self, sink):
        self.sink = sink

    def get_by_name(self, name):
        return self.sink


class FakePipeline:
    def __init__(self):
        self.states = []
        self.props = {}
        self.seeks = 0
        self.bus = FakeBus()

    def set_property(self, key, value):
        self.props[key] = value

    def set_state(self, state):
        self.states.append(state)

    def get_bus(self):
        return self.bus

    def seek_simple(self, fmt, flags, pos):
        self.seeks += 1

    def query_position(self, fmt):
        return True, 0

    def query_duration(self, fmt):
        return True, 10 * FakeGst.SECOND

    @property
    def state(self):
        return self.states[-1] if self.states else None


class FakeGst:
    SECOND = 1_000_000_000
    CLOCK_TIME_NONE = 2 ** 64 - 1
    State = types.SimpleNamespace(PLAYING="playing", PAUSED="paused", NULL="null")
    Format = types.SimpleNamespace(TIME=1)
    SeekFlags = types.SimpleNamespace(FLUSH=1, KEY_UNIT=2)
    MessageType = types.SimpleNamespace(ERROR=1, EOS=2, WARNING=4)
    MapFlags = types.SimpleNamespace(READ=1)

    last_pipeline: FakePipeline | None = None

    @staticmethod
    def parse_bin_from_description(desc, ghost):
        return FakeBin(FakeAppsink())

    class ElementFactory:
        @staticmethod
        def make(name, _):
            if not name.startswith("playbin"):
                return types.SimpleNamespace(factory=name)
            FakeGst.last_pipeline = FakePipeline()
            return FakeGst.last_pipeline


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setattr(video_module, "_gst_ready", True)
    monkeypatch.setattr(video_module, "Gst", FakeGst)
    p = video_module.VideoPlayer((16, 9))
    yield p
    p.stop()


def _age(player, seconds):
    """Pretend the video has been running for ``seconds``."""
    player._started -= seconds


def test_a_video_plays_to_the_end_by_default(player):
    player.play("/x/clip.mp4")
    _age(player, 3600)                  # an hour in, with no cap set
    assert player.poll() is None         # no frame in the fake, but still live
    assert player.playing


def test_max_seconds_stops_the_player_itself(player):
    player.max_seconds = 30.0
    player.play("/x/clip.mp4")
    _age(player, 29.0)
    player.poll()
    assert player.playing
    _age(player, 2.0)
    player.poll()
    assert not player.playing
    # Torn down, not left paused.  The last frame is already a texture and
    # stays on screen for the crossfade either way; what a paused pipeline does
    # keep is the one hardware decoder the Pi has, and the next video needs it.
    assert FakeGst.last_pipeline.state == FakeGst.State.NULL


def test_end_of_stream_ends_playback_when_not_looping(player):
    player.play("/x/clip.mp4")
    FakeGst.last_pipeline.bus.post_eos()
    player.poll()
    assert not player.playing
    assert FakeGst.last_pipeline.seeks == 0


def test_looping_repeats_only_inside_its_window(player):
    player.loop = True
    player.max_seconds = 60.0
    player.play("/x/clip.mp4")

    FakeGst.last_pipeline.bus.post_eos()
    player.poll()
    assert player.playing and FakeGst.last_pipeline.seeks == 1

    _age(player, 61.0)
    FakeGst.last_pipeline.bus.post_eos()
    player.poll()
    assert not player.playing
    assert FakeGst.last_pipeline.seeks == 1      # no further repeat


def test_pausing_does_not_eat_the_window(player):
    player.max_seconds = 30.0
    player.play("/x/clip.mp4")
    _age(player, 10.0)
    player.pause(True)
    _age(player, 100.0)                 # a long time spent paused
    player._paused_at -= 100.0
    player.pause(False)
    assert player.elapsed == pytest.approx(10.0, abs=1.0)
    assert not player.expired()


# ---------------------------------------------------------------------------
# The slideshow side
# ---------------------------------------------------------------------------

class FakeTexture:
    def update(self, data, w, h):
        self.last = (w, h)


class FakeSlide:
    def __init__(self, meta):
        self.meta = meta
        self.texture = FakeTexture()
        self.flip_v = False
        self.kenburns = False
        self.started = time.monotonic()
        self.duration = 0.0


class FakeRenderer:
    def __init__(self, slide, in_transition=False):
        self.current = slide
        self.in_transition = in_transition


class FakePlayer:
    def __init__(self, playing=True):
        self.playing = playing
        self.stopped = False

    def poll(self):
        return None

    def stop(self):
        self.stopped = True


def _frame(**slideshow):
    from picframe3.app import PicFrame
    from picframe3.config import Config

    cfg = Config()
    for key, value in slideshow.items():
        setattr(cfg.slideshow, key, value)
    return PicFrame(cfg)


def _video_slide(path="/x/clip.mp4"):
    meta = types.SimpleNamespace(is_video=True, video_path=path, fit="cover")
    return FakeSlide(meta)


def _record(duration, is_video=True):
    from picframe3.library.db import Record

    fields = dict.fromkeys(Record.__dataclass_fields__)
    fields.update(id=1, path="/x/clip.mp4", folder="/x", basename="clip.mp4",
                  ext=".mp4", mtime=0.0, size=1, is_video=is_video,
                  orientation=1, is_portrait=False, duration=duration,
                  play_count=0, hidden=False, indexed_at=0.0, tags=[])
    return Record(**fields)


def test_a_video_gets_its_own_length_not_the_interval():
    frame = _frame(interval=15.0, transition_time=2.0)
    assert frame._slide_duration([_record(300.0)]) == pytest.approx(302.0)
    assert frame._slide_duration([_record(None, is_video=False)]) == 15.0


def test_max_seconds_shortens_the_expected_length():
    frame = _frame(interval=15.0, transition_time=2.0, video_max_seconds=30.0)
    assert frame._slide_duration([_record(300.0)]) == pytest.approx(32.0)
    assert frame._video_window() == 30.0


def test_looping_repeats_inside_the_still_interval():
    frame = _frame(interval=180.0, transition_time=2.0, video_loop=True)
    assert frame._video_window() == 180.0
    assert frame._slide_duration([_record(8.0)]) == pytest.approx(182.0)


def test_without_looping_a_video_runs_to_the_end():
    frame = _frame()
    assert frame._video_window() == 0.0          # 0 = play it out


def test_the_video_waits_for_the_fade_to_finish():
    frame = _frame()
    started = []
    frame.renderer = FakeRenderer(_video_slide(), in_transition=True)
    frame._start_video = lambda path: started.append(path)
    frame._next_change_at = time.monotonic()     # would be due right now

    frame._tick_video()
    assert started == []                          # nothing moves mid-crossfade
    assert frame._next_change_at > time.monotonic()   # and the slide is held

    frame.renderer.in_transition = False
    frame._tick_video()
    assert started == ["/x/clip.mp4"]


def test_the_clock_never_cuts_a_playing_video_short():
    frame = _frame(interval=1.0)
    frame.renderer = FakeRenderer(_video_slide())
    frame.video = FakePlayer(playing=True)
    frame._video_started = True
    frame._next_change_at = time.monotonic() - 5.0    # long overdue

    frame._tick_video()
    assert frame._next_change_at > time.monotonic()


def test_the_slide_ends_the_moment_the_player_does():
    frame = _frame(interval=600.0)
    frame.renderer = FakeRenderer(_video_slide())
    frame.video = FakePlayer(playing=False)
    frame._video_started = True
    frame._next_change_at = time.monotonic() + 600.0

    frame._tick_video()
    assert frame._next_change_at <= time.monotonic()


def test_a_stuck_video_moves_on_instead_of_starting_again(monkeypatch):
    """After 3.16.0 a stuck film was restarted from the top every 20 s (#15)."""
    from picframe3 import slideshow as ss

    clock = [1000.0]
    monkeypatch.setattr(ss.time, "monotonic", lambda: clock[0])
    frame = _frame(interval=600.0)
    frame.renderer = FakeRenderer(_video_slide())
    player = FakePlayer(playing=True)
    player.position = 3.0
    player.paused = False
    player.stop = lambda: setattr(player, "playing", False)
    frame.video = player
    frame._video_started = True
    started = []
    frame._start_video = lambda path: started.append(path)

    frame._tick_video()                                  # first look at 3.0 s
    clock[0] += ss.VIDEO_STALL_SECONDS + 1
    frame._tick_video()                                  # stuck: player stopped
    assert player.playing is False
    frame._tick_video()                                  # the next tick
    assert started == []                                 # not started again
    assert frame._next_change_at <= clock[0]             # the slide is over


def test_a_video_slide_counts_as_moving_until_it_starts():
    frame = _frame()
    frame.renderer = FakeRenderer(_video_slide())
    assert frame._video_pending()
    assert frame._animating(time.monotonic())
    frame._video_started = True
    assert not frame._video_pending()


def test_the_countdown_reports_what_is_left_of_the_film():
    frame = _frame()
    frame.renderer = FakeRenderer(_video_slide())
    frame._video_started = True
    frame.video = FakePlayer(playing=True)
    frame.video.duration, frame.video.position = 90.0, 12.0
    frame.video.loop, frame.video.max_seconds, frame.video.elapsed = False, 0.0, 12.0
    frame._next_change_at = time.monotonic() + 0.5   # pushed, as it is every tick

    assert frame._next_change_in(time.monotonic()) == pytest.approx(78.0)

    frame.video.max_seconds, frame.video.elapsed = 30.0, 12.0
    assert frame._next_change_in(time.monotonic()) == pytest.approx(18.0)


# ---------------------------------------------------------------------------
# Poster frames: the loader thread must always come back
# ---------------------------------------------------------------------------

class FakePosterSink:
    """Records what was pulled, and how patiently."""

    def __init__(self, sample=None):
        self.sample = sample
        self.calls = []

    def emit(self, name, *args):
        self.calls.append((name, args))
        return self.sample


class FakePosterPipeline:
    def __init__(self, sink, change):
        self.sink = sink
        self.change = change
        self.states = []

    def get_by_name(self, name):
        return self.sink

    def set_state(self, state):
        self.states.append(state)

    def get_state(self, timeout):
        return self.change, None, None

    def query_duration(self, fmt):
        return False, 0


def _poster_gst(monkeypatch, sink, change):
    """FakeGst wired up for poster_frame, plus the pipeline it will build."""
    pipeline = FakePosterPipeline(sink, change)
    gst = types.SimpleNamespace(
        SECOND=FakeGst.SECOND,
        State=FakeGst.State,
        Format=FakeGst.Format,
        SeekFlags=FakeGst.SeekFlags,
        MapFlags=FakeGst.MapFlags,
        StateChangeReturn=types.SimpleNamespace(SUCCESS="success", ASYNC="async",
                                               FAILURE="failure"),
        parse_launch=lambda desc: pipeline,
    )
    monkeypatch.setattr(video_module, "_gst_ready", True)
    monkeypatch.setattr(video_module, "Gst", gst)
    return gst, pipeline


def test_a_video_that_never_prerolls_does_not_hang_the_loader(monkeypatch):
    """The blocker: one broken file used to take a loader thread with it.

    ``pull-preroll`` blocks for ever, and the state change that said the file
    was never going to preroll was thrown away.  A handful of such files and
    the frame has no loader threads left.
    """
    sink = FakePosterSink()
    gst, pipeline = _poster_gst(monkeypatch, sink, "failure")

    assert video_module.poster_frame("/x/broken.mp4", (32, 24), timeout=1.0) is None
    assert [name for name, _ in sink.calls] == [], "it waited for a preroll anyway"
    assert pipeline.states[-1] == FakeGst.State.NULL, "the decoder was not released"


def test_the_preroll_pull_always_has_a_deadline(monkeypatch):
    sink = FakePosterSink(sample=None)
    gst, pipeline = _poster_gst(monkeypatch, sink, "success")

    assert video_module.poster_frame("/x/slow.mp4", (32, 24), timeout=2.0) is None
    assert [name for name, _ in sink.calls] == ["try-pull-preroll"]
    assert sink.calls[0][1] == (2 * FakeGst.SECOND,)
    assert pipeline.states[-1] == FakeGst.State.NULL


# --------------------------------------------------------------------------
# What the board can decode
# --------------------------------------------------------------------------

PI4 = "Raspberry Pi 4 Model B Rev 1.4"
PI5 = "Raspberry Pi 5 Model B Rev 1.0"


def test_no_note_for_1080p_on_a_pi4():
    assert video_module._hw_decode_note(1920, 1080, "video/x-h264", model=PI4) is None


def test_4k_h264_on_a_pi4_names_the_missing_decoder():
    note = video_module._hw_decode_note(3840, 2160, "video/x-h264", model=PI4)
    assert note is not None
    assert "3840x2160" in note
    assert "no H.264 decoder" in note


def test_4k_hevc_on_a_pi4_blames_the_bandwidth_not_the_decoder():
    note = video_module._hw_decode_note(3840, 2160, "video/x-h265", model=PI4)
    assert note is not None
    assert "memory bandwidth" in note


def test_unknown_codec_still_warns_above_1080p():
    assert video_module._hw_decode_note(2560, 1440, "", model=PI4) is not None


def test_a_pi5_gets_no_note_at_4k():
    assert video_module._hw_decode_note(3840, 2160, "video/x-h264", model=PI5) is None


def test_off_a_pi_there_is_nothing_to_say():
    assert video_module._hw_decode_note(3840, 2160, "video/x-h264", model="") is None


# --------------------------------------------------------------------------
# Clips filmed upright
# --------------------------------------------------------------------------
#
# A phone records a portrait clip as landscape pixels plus a flag that says
# "turn me a quarter".  VLC on a PC honours the flag; a pipeline without a
# videoflip in it does not, and the clip plays lying on its side.

def test_the_player_turns_the_picture_before_scaling_it(monkeypatch):
    descs = []

    def parse_bin(desc, ghost):
        descs.append(desc)
        return FakeBin(FakeAppsink())

    monkeypatch.setattr(video_module, "_gst_ready", True)
    monkeypatch.setattr(video_module, "Gst", FakeGst)
    monkeypatch.setattr(FakeGst, "parse_bin_from_description", staticmethod(parse_bin))
    p = video_module.VideoPlayer((16, 9))
    try:
        assert p.play("/x/upright.mp4")
    finally:
        p.stop()
    (desc,) = descs
    assert "videoflip video-direction=auto" in desc
    # Before the scaler, so the bars go left and right of the upright picture.
    assert desc.index("videoflip") < desc.index("videoscale")


def test_the_poster_frame_is_turned_too(monkeypatch):
    sink = FakePosterSink(sample=None)
    gst, pipeline = _poster_gst(monkeypatch, sink, "success")
    descs = []
    gst.parse_launch = lambda desc: descs.append(desc) or pipeline

    video_module.poster_frame("/x/upright.mp4", (32, 24), timeout=1.0)
    (desc,) = descs
    assert "videoflip video-direction=auto" in desc
    assert desc.index("videoflip") < desc.index("videoscale")


@pytest.mark.parametrize("tag, exif", [
    ("rotate-0", 1), ("rotate-90", 6), ("rotate-180", 3), ("rotate-270", 8),
    ("flip-rotate-0", 2), ("flip-rotate-180", 4),
    ("flip-rotate-90", 7), ("flip-rotate-270", 5),
])
def test_every_orientation_tag_has_an_exif_number(tag, exif):
    assert video_module._ORIENTATION_TAG[tag] == exif


def _real_clip(tmp_path, rotation):
    """A 64x36 landscape clip whose header says to turn it ``rotation`` degrees."""
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    plain = tmp_path / "plain.mp4"
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=size=64x36:rate=10:duration=1",
                    "-pix_fmt", "yuv420p", str(plain)], check=True)
    done = subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                           "-display_rotation", str(rotation), "-i", str(plain),
                           "-c", "copy", str(clip)])
    if done.returncode != 0:
        pytest.skip("this ffmpeg cannot write a display matrix")
    return str(clip)


def test_a_clip_filmed_upright_comes_out_upright(tmp_path):
    """Real GStreamer, when there is one: the poster stands up and is pillarboxed."""
    if not video_module.available():
        pytest.skip("GStreamer is not installed")
    clip = _real_clip(tmp_path, -90)        # what an iPhone writes for portrait

    info = video_module.probe(clip)
    assert info["orientation"] in (6, 8)

    image = video_module.poster_frame(clip, (160, 90))
    assert image is not None
    left, top, right, bottom = image.convert("L").point(
        lambda v: 255 if v > 20 else 0).getbbox()
    assert right - left < bottom - top, "the clip still lies on its side"


def test_frames_are_handed_over_at_the_clip_size_not_the_screen_size(monkeypatch):
    """Scaling to the screen on the CPU made 4K video stutter (issue #9)."""
    descs = []

    def parse_bin(desc, ghost):
        descs.append(desc)
        return FakeBin(FakeAppsink())

    monkeypatch.setattr(video_module, "_gst_ready", True)
    monkeypatch.setattr(video_module, "Gst", FakeGst)
    monkeypatch.setattr(FakeGst, "parse_bin_from_description", staticmethod(parse_bin))
    p = video_module.VideoPlayer((3840, 2160))
    try:
        assert p.play("/x/clip.mp4")
    finally:
        p.stop()
    (desc,) = descs
    assert "3840" not in desc and "width=" not in desc and "add-borders" not in desc
    assert "pixel-aspect-ratio=1/1" in desc


# -- a muted video still decodes its sound (#15) ------------------------------

def test_a_muted_video_sends_its_sound_nowhere_instead_of_switching_it_off(monkeypatch):
    """Clearing the audio flag froze playbin3 on a Fuji clip after 1.4 %."""
    monkeypatch.setattr(video_module, "_gst_ready", True)
    monkeypatch.setattr(video_module, "Gst", FakeGst)
    p = video_module.VideoPlayer((16, 9), mute=True)
    try:
        assert p.play("/x/DSCF6310.MOV")
        props = FakeGst.last_pipeline.props
        assert props["flags"] == 0x1 | 0x2              # the sound track stays selected
        assert props["audio-sink"].factory == "fakesink"
    finally:
        p.stop()


def test_a_video_with_sound_uses_the_default_audio_output(player):
    player.mute = False
    assert player.play("/x/clip.mp4")
    props = FakeGst.last_pipeline.props
    assert props["flags"] == 0x1 | 0x2
    assert "audio-sink" not in props
