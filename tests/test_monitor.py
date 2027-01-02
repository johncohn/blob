import sys, threading, time, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import blob_monitor as bm, mido

class FakeOut:
    def __init__(s): s.sent=[]
    def send_message(s,m): s.sent.append(tuple(m))
    def close_port(s): pass

def make():
    m = bm.BlobMonitor.__new__(bm.BlobMonitor)
    m.lock=threading.Lock(); m.mode="IDLE"; m.events=[]; m.play_pos=0.0; m.rec_start=0.0
    m.filename=""; m.log=[]; m.loop_mode=False; m._last_servo_cc=None; m._last_servo_val=0
    m.rec_duration=0.0; m._wired_count=0; m._osc_peers={}; m._osc_sock=None
    m._rec_custom_name=""; m._env_state={}; m.stop_evt=threading.Event(); m._play_thr=None
    m.mid_out=FakeOut(); m.mid_fb=FakeOut(); m._out_needs_reconnect=False
    return m

tmp=Path(tempfile.mkdtemp()); bm.REC_DIR=tmp
m=make()
# live iPad input on ch2: env + servo
for cc,v in [(34,40),(35,100),(33,127),(16,90)]:
    m._on_midi_inner(([0xB1,cc,v],0))
assert m._env_state=={34:40,35:100,33:127}, m._env_state
assert (0xB0,34,40) in m.mid_out.sent, "forwarded to M4 on ch1"
# record: snapshot at t=0, then a servo move and an env change
m._start_record()
assert [(e["t"],e["cc"],e["val"]) for e in m.events]==[(0.0,33,127),(0.0,34,40),(0.0,35,100)], m.events
time.sleep(0.05); m._on_midi_inner(([0xB1,16,100],0)); m._on_midi_inner(([0xB1,35,20],0))
m._stop_record()
f=tmp/"latest.mid"; assert f.exists()
evs,dur=bm.midi_to_events(mido.MidiFile(str(f)))
assert [(e["cc"],e["val"]) for e in evs if e["t"]==0.0]==[(33,127),(34,40),(35,100)], evs
assert any(e["cc"]==35 and e["val"]==20 for e in evs)
# change live state, then play back: the t=0 snapshot must restore the recorded state
m._on_midi_inner(([0xB1,35,5],0)); m._on_midi_inner(([0xB1,33,0],0))
m.mid_out.sent.clear()
m.events, m.rec_duration = evs, dur
m.loop_mode=False; m.stop_evt.clear(); m.mode="PLAYING"
m._play_fn(evs, dur)
first=m.mid_out.sent[:3]
assert first==[(0xB0,33,127),(0xB0,34,40),(0xB0,35,100)], first
assert m._env_state[35]==20 and m._env_state[33]==127, m._env_state   # tracks playback too
# recording with no env ever touched → no snapshot events
m2=make(); m2._start_record(); assert m2.events==[]
# reconnect resend: simulate the loop body
class FakeRt:
    def __init__(s): s.sent=[]
    def get_ports(s): return ["Feather M4 CAN:0"]
    def open_port(s,i): pass
    def send_message(s,msg): s.sent.append(tuple(msg))
fake=FakeRt(); bm.rtmidi.MidiOut=lambda *a,**k: fake
m._out_keywords=["feather"]; m._out_needs_reconnect=True
orig_sleep=bm.time.sleep; calls=[0]
def sl(x):
    calls[0]+=1
    if calls[0]>1: raise SystemExit
bm.time.sleep=sl
try: m._reconnect_out_loop()
except SystemExit: pass
bm.time.sleep=orig_sleep
assert sorted(fake.sent)==sorted((0xB0,c,v) for c,v in m._env_state.items()), fake.sent
assert m._out_needs_reconnect is False
# concurrency: snapshot while another thread hammers _env_state
m3=make(); stop=threading.Event()
def hammer():
    i=0
    while not stop.is_set(): m3._send_cc(32+(i%11),i%128); i+=1
t=threading.Thread(target=hammer); t.start()
for _ in range(2000):
    m3.mode="IDLE"; m3._start_record()
stop.set(); t.join()
# dropped ALSA subscription (M4 replugged) is detected from `aconnect -l`
ACON = """client 20: 'Feather M4 CAN' [type=kernel,card=1]
    0 'Feather M4 CAN MIDI 1'
client 130: 'RtMidiOut Client' [type=user,pid=4242]
    0 'RtMidi output   '
%sclient 131: 'BlobFeedback' [type=user,pid=4242]
    0 'BlobFeedback    '
"""
class _R: pass
def _acon(txt):
    def run(*a, **k):
        r=_R(); r.stdout=txt; return r
    return run
o_run,o_pid,o_which=bm.subprocess.run,bm.os.getpid,bm.shutil.which
bm.os.getpid=lambda:4242; bm.shutil.which=lambda x:"/usr/bin/aconnect"
bm.subprocess.run=_acon(ACON % "\tConnecting To: 20:0\n")
assert m3._out_link_dropped() is False
bm.subprocess.run=_acon(ACON % "")
assert m3._out_link_dropped() is True
bm.subprocess.run,bm.os.getpid,bm.shutil.which=o_run,o_pid,o_which
# SET (play filename) pulls the edited copy from Drive first, then loads it
def _mkmid(path, val):
    mf=mido.MidiFile(); tr=mido.MidiTrack(); mf.tracks.append(tr)
    tr.append(mido.Message('control_change', channel=0, control=16, value=val, time=0))
    tr.append(mido.Message('control_change', channel=0, control=16, value=64, time=480))
    mf.save(str(path))
_mkmid(tmp/"bens_spiral.mid", 10)                 # stale local copy
calls=[]
def _drive(cmd, **k):
    calls.append(cmd); _mkmid(tmp/"bens_spiral.mid", 99)   # "download" the edited one
    r=_R(); r.returncode=0; r.stderr=""; return r
o_run,o_which=bm.subprocess.run,bm.shutil.which
bm.subprocess.run=_drive; bm.shutil.which=lambda x:"/usr/bin/rclone"
m4=make(); m4._fetch_then_load("Spiral")
assert calls and calls[0][:4]==["rclone","copy","gdrive:",str(tmp)], calls
assert "--include" in calls[0] and "*spiral*.mid" in calls[0], calls
assert m4.filename.endswith("bens_spiral.mid") and any(e["val"]==99 for e in m4.events), m4.events
# Drive unreachable: falls back to the local copy, still loads
def _slow(cmd, **k): raise bm.subprocess.TimeoutExpired(cmd, 8)
bm.subprocess.run=_slow
m5=make(); m5._fetch_then_load("bens_spiral")
assert m5.filename.endswith("bens_spiral.mid") and m5.events, "offline fallback"
# OSC SET must not block: handler only starts a thread
bm.subprocess.run=lambda *a,**k: time.sleep(1)
def _oscs(addr, sval):
    pad=lambda b: b+b"\0"*(4-len(b)%4)
    return pad(addr.encode())+pad(b",s")+pad(sval.encode())
m6=make(); m6._send_osc_string=lambda *a: None; t0=time.time()
m6._osc_handle(_oscs("/blob/play/filename","bens_spiral"), "10.0.0.9")
assert time.time()-t0 < 0.2, "OSC handler blocked on Drive"
time.sleep(1.3); assert m6.filename.endswith("bens_spiral.mid"), "loaded after fetch"
bm.subprocess.run,bm.shutil.which=o_run,o_which
# File picker: LIST → rows newest first, paging, tap a row → loads that file
import os, struct
ft=Path(tempfile.mkdtemp()); bm.REC_DIR=ft
for k in range(23):
    _mkmid(ft/f"take_{k:02d}.mid", 10+k); os.utime(ft/f"take_{k:02d}.mid", (1000+k, 1000+k))
_mkmid(ft/"latest.mid", 1)
def _oscf(addr, v=1.0):
    pad=lambda b: b+b"\0"*(4-len(b)%4)
    return pad(addr.encode())+pad(b",f")+struct.pack(">f", v)
sent=[]
bm.shutil.which=lambda x: None          # no rclone: skip the Drive refresh
m7=make(); m7._send_osc_string=lambda path, t: sent.append((path, t))
m7._osc_handle(_oscf("/blob/files/open"), "10.0.0.9")
rows=dict(sent)
assert rows["/blob/files/row/0"]=="take_22" and rows["/blob/files/row/9"]=="take_13", rows
assert rows["/blob/files/info"]=="page 1/3 · 23 files", rows
sent.clear(); m7._osc_handle(_oscf("/blob/files/next", 0.0), "10.0.0.9")   # release: ignored
assert not sent, sent
for _ in range(5): m7._osc_handle(_oscf("/blob/files/next"), "10.0.0.9")  # clamps at last page
rows=dict(sent)
assert rows["/blob/files/row/0"]=="take_02" and rows["/blob/files/row/3"]=="" , rows
assert rows["/blob/files/info"]=="page 3/3 · 23 files", rows
m7._osc_handle(_oscf("/blob/files/prev"), "10.0.0.9")
sent.clear(); m7._osc_handle(_oscf("/blob/files/pick/4"), "10.0.0.9")   # page 2, row 4
time.sleep(0.3)
assert m7.filename.endswith("take_08.mid") and any(e["val"]==18 for e in m7.events), m7.filename
assert ("/blob/play/filename", "take_08") in sent, sent
m7._osc_handle(_oscf("/blob/files/pick/12"), "10.0.0.9")               # bad row: ignored
m7._send_file_page(); assert dict(sent)["/blob/files/row/4"]=="> take_08", "loaded marked"
bm.shutil.which=o_which; bm.REC_DIR=tmp
print("ALL MONITOR TESTS PASSED")
