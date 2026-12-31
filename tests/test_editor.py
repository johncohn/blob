"""tools/blob_editor.html: its MIDI reader/writer round-trips with blob_monitor, and edits
behave (the lane resumes after an edit; cut/paste keep lanes in step). Needs node."""
import json, random, re, shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import blob_monitor as bm, mido

if not shutil.which("node"):
    print("SKIP editor tests (node not installed)"); sys.exit(0)

html = (ROOT / "tools/blob_editor.html").read_text()
core = re.search(r'<script id="blob-core">(.*?)</script>', html, re.S).group(1)
tmp = Path(tempfile.mkdtemp())
(tmp / "core.js").write_text(core)

def node(js):
    r = subprocess.run(["node", "-e", f"const C=require({json.dumps(str(tmp/'core.js'))});\n{js}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout

# 1. A Pi-written recording → editor parse + write → Pi reads identical events.
random.seed(1)
evs = [{"t": 0.0, "cc": cc, "val": v} for cc, v in [(32, 40), (33, 0), (34, 60)]]
t = 0.0
for _ in range(400):
    t += random.choice([0.01, 0.03, 0.2, 1.5])
    evs.append({"t": t, "cc": random.choice(bm.SERVO_CCS + [32, 37]), "val": random.randint(0, 127)})
src, out = tmp / "src.mid", tmp / "out.mid"
bm.events_to_midi(evs, duration=t + 2.0).save(str(src))
node(f"""const fs=require('fs');const r=C.parseMidi(fs.readFileSync({json.dumps(str(src))}));
if(r.warnings.length) throw new Error(r.warnings.join());
fs.writeFileSync({json.dumps(str(out))}, C.writeMidi(r.lanes, r.duration));""")
a, da = bm.midi_to_events(mido.MidiFile(str(src)))
b, db = bm.midi_to_events(mido.MidiFile(str(out)))
key = lambda e: (round(e["t"] * 1920), e["cc"], e["val"])
assert sorted(map(key, a)) == sorted(map(key, b)), "events changed in round trip"
assert abs(da - db) < 1e-3, (da, db)
assert mido.MidiFile(str(out)).type == 0

# 2. Edit operations.
print(node(r"""
const assert=require('assert');
const L=[{t:0,v:64},{t:1,v:90},{t:2,v:64},{t:5,v:30}];
const vals=a=>a.map(e=>[+e.t.toFixed(3),e.v]);
// draw a stroke over 1.5–3 s: afterwards the lane resumes 64 (value at 3 s), 5 s event kept
let d=C.applyStroke(L,[{t:1.5,v:100},{t:3,v:120}]);
assert.strictEqual(C.valueAt(d,1.6)>=100,true);
assert.strictEqual(C.valueAt(d,3.01),64);
assert.strictEqual(C.valueAt(d,5),30);
assert.ok(d.every((e,i)=>!i||d[i-1].t<=e.t),'sorted');
// clear 0.5–1.5: 64 carries through, then resumes 90 at 1.5
let c=C.clearRange(L,0.5,1.5);
assert.deepStrictEqual(vals(c),[[0,64],[1.501,90],[2,64],[5,30]]);
// set 1–4 to 64: one long stop, 5 s event kept
assert.deepStrictEqual(vals(C.setRange(L,1,4,64)),[[0,64],[5,30]]);
// cut 1.5–4.5 from two lanes: everything after moves 3 s earlier, value at 4.5 resumes at 1.5
let k=C.cutTime({16:L,17:[{t:4,v:10}]},1.5,4.5,6);
assert.deepStrictEqual(vals(k.lanes[16]),[[0,64],[1,90],[1.5,64],[2,30]]);
assert.deepStrictEqual(vals(k.lanes[17]),[[1.5,10]]);
assert.strictEqual(k.duration,3);
// copy 1–2 of lane 16, insert at 4: lane 17 shifts too; lane 16 resumes its old value after
let clip=C.copyRange({16:L},[16],1,2);
assert.deepStrictEqual(clip,{len:1,lanes:{16:[{t:0,v:90}]}});
let ins=C.insertClip({16:L,17:[{t:4,v:10}]},clip,4,6);
assert.deepStrictEqual(vals(ins.lanes[16]),[[0,64],[1,90],[2,64],[4,90],[5,64],[6,30]]);
assert.deepStrictEqual(vals(ins.lanes[17]),[[5,10]]);
assert.strictEqual(ins.duration,7);
// paste the clip over lane 20 at 3 (mapped): no shifting
let po=C.pasteOver({16:L},clip,3,6,{16:20});
assert.deepStrictEqual(vals(po.lanes[20]),[[3,90]]);
assert.deepStrictEqual(vals(po.lanes[16]),vals(L));
// move: servo stopped (64) until a start ramp at 10–10.2 s, runs at 120, stops at 20.
const S=[{t:0,v:64},{t:10,v:90},{t:10.1,v:110},{t:10.2,v:120},{t:20,v:64}];
let late=C.moveRange(S,9.9,10.3,5);                 // start 5 s later
assert.deepStrictEqual(vals(late),[[0,64],[15,90],[15.1,110],[15.2,120],[20,64]]);
let early=C.moveRange(S,9.9,10.3,-4);               // start 4 s earlier
assert.deepStrictEqual(vals(early),[[0,64],[6,90],[6.1,110],[6.2,120],[20,64]]);
let stopLate=C.moveRange(S,19.9,20.1,3);            // stop 3 s later
assert.deepStrictEqual(vals(stopLate),[[0,64],[10,90],[10.1,110],[10.2,120],[23,64]]);
let stopEarly=C.moveRange(S,19.9,20.1,-6);          // stop 6 s earlier
assert.deepStrictEqual(vals(stopEarly),[[0,64],[10,90],[10.1,110],[10.2,120],[14,64]]);
let past=C.moveRange(S,9.9,10.3,15);                // start dragged past the old stop: runs, then stops
assert.strictEqual(C.valueAt(past,19),64); assert.strictEqual(C.valueAt(past,25.3),120);
assert.strictEqual(C.valueAt(past,26),64);
// edge drag: the 3-event start ramp is one cluster; shifting it can't pass its neighbours
assert.deepStrictEqual(C.findCluster(S,2,0.15),[1,3]);
let sh=C.shiftEvents(S,1,3,4);
assert.deepStrictEqual(vals(sh.arr),[[0,64],[14,90],[14.1,110],[14.2,120],[20,64]]);
let clamp=C.shiftEvents(S,1,3,50);                   // stops just before the stop event
assert.ok(clamp.arr[3].t<20 && clamp.arr[3].t>19.99, clamp.arr[3].t);
assert.strictEqual(C.shiftEvents(S,1,3,-50).arr[1].t>0,true);
// tidy: runs within 0.5 s become one step at the run's start with its final value
const R=[{t:0,v:64},{t:5,v:70},{t:5.1,v:90},{t:5.3,v:120},{t:9,v:120},{t:12,v:64},{t:12.2,v:60},{t:12.3,v:64},{t:20,v:30}];
let td=C.tidy(R,0,Infinity,0.5);
assert.deepStrictEqual(vals(td.arr),[[0,64],[5,120],[9,120],[12,64],[20,30]]);
// a run that comes back to where it started is a glitch and disappears
assert.deepStrictEqual(vals(C.tidy([{t:0,v:64},{t:3,v:70},{t:3.1,v:64}],0,Infinity,0.5).arr),[[0,64]]);
assert.strictEqual(td.runs,2);
assert.deepStrictEqual(vals(C.tidy(R,0,8,0.5).arr),[[0,64],[5,120],[9,120],[12,64],[12.2,60],[12.3,64],[20,30]]);
// a slow move (run longer than maxSpan) is left alone
const slow=[{t:0,v:64}];for(let k=1;k<=30;k++)slow.push({t:10+k*0.1,v:64+k*2});
assert.strictEqual(C.tidy(slow,0,Infinity,0.5,2).runs,0);
assert.strictEqual(C.tidy(slow,0,Infinity,0.5,5).runs,1);
console.log('ok');
"""), end="")
print("ALL EDITOR TESTS PASSED")
