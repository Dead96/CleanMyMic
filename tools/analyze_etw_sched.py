"""Analyze an xperf dump filtered to scheduler/audio events (see docs/results.md, ETW section).

Produce the input from an ETL with (cmd):
  xperf -i audio_gaps.etl -a dumper | findstr /R /C:"IAudioRenderClient" /C:"^ *ReadyThread," /C:"^ *CSwitch," /C:"^ *DPC," > sched.txt
Then run this script from the folder that contains sched.txt. Splits every long gap between the render thread's
GetBuffer calls into: waiting for the signal from audiodg | ready->running | running->GetBuffer, and looks at the
audiodg thread that signals the event.
"""
import bisect
import collections
import re


def pid_of(s):
    m = re.search(r"\(\s*(\d+)\)", s); return int(m.group(1)) if m else None

getbuf, rel, ready, csw = [], [], [], []
with open("sched.txt", encoding="utf-8", errors="replace") as f:
    for line in f:
        s = line.lstrip()
        if s.startswith("Microsoft.Windows.Audio.Client.Streaming/IAudioRenderClient::"):
            p = [x.strip() for x in s.split(",")]
            if p[1] == "TimeStamp":
                continue
            name = p[0].split("::")[1].strip("/")
            ts, proc, tid = int(p[1]), p[2], int(p[3])
            if proc.startswith("python.exe"):
                (getbuf if name == "GetBuffer" else rel).append((ts, tid, p[4]))
        elif s.startswith("ReadyThread,"):
            p = [x.strip() for x in s.split(",")]
            if len(p) >= 10 and not p[1].startswith("TimeStamp"):
                ready.append((int(p[1]), p[2], int(p[3]), p[4], int(p[5]), p[8], p[9]))   # ts, readier proc, tid, rdy proc, rdy tid, cpu, inDPC
        elif s.startswith("CSwitch,"):
            p = [x.strip() for x in s.split(",")]
            if len(p) >= 17 and not p[1].startswith("TimeStamp"):
                csw.append((int(p[1]), p[2], int(p[3]), p[4], p[7], p[8], int(p[9]), p[16]))  # ts,newproc,newtid,npri,waittime,oldproc,oldtid,cpu
print("python GetBuffer events:", len(getbuf), "ReleaseBuffer:", len(rel))
tids = collections.Counter(t for _, t, _ in getbuf)
print("render TIDs:", tids.most_common(3))
RT = tids.most_common(1)[0][0]
gb = sorted(ts for ts, t, _ in getbuf if t == RT)
iv = [(gb[i], gb[i] - gb[i - 1]) for i in range(1, len(gb))]
vals = sorted(v for _, v in iv)
q = lambda p: vals[min(len(vals) - 1, int(p * len(vals)))] / 1000
print(f"GetBuffer intervals (ETL clock): n={len(vals)} p50={q(.5):.2f} p99={q(.99):.2f} p99.9={q(.999):.2f} max={vals[-1]/1000:.1f} ms; >8 ms: {sum(v>8000 for v in vals)}; >5 ms: {sum(v>5000 for v in vals)}")

rdy_to_me = sorted((ts, rp, rt_, c, d) for ts, rp, rt_, rpn, rtid, c, d in ready if rtid == RT for rp, rt_ in [(rp, rt_)] ) if False else \
            sorted((ts, rproc, rtid_readier, cpu, indpc) for ts, rproc, rtid_readier, _p, rtid, cpu, indpc in ready if rtid == RT)
rdy_ts = [x[0] for x in rdy_to_me]
cs_me = sorted((ts, np_, w, oldp, oldt, cpu) for ts, _np, nt, np_, w, oldp, oldt, cpu in csw if nt == RT)
cs_ts = [x[0] for x in cs_me]

# scheduling delay for every cycle: ready -> next context switch in
delays = []
for ts, rproc, rt_, cpu, indpc in rdy_to_me:
    i = bisect.bisect_left(cs_ts, ts)
    if i < len(cs_ts): delays.append((cs_ts[i] - ts, ts))
dv = sorted(d for d, _ in delays)
if dv:
    qq = lambda p: dv[min(len(dv) - 1, int(p * len(dv)))]
    print(f"ready->running of the render thread: n={len(dv)} p50={qq(.5)} us p99={qq(.99)} us p99.9={qq(.999)} us max={dv[-1]} us; >1 ms: {sum(d>1000 for d in dv)}; >5 ms: {sum(d>5000 for d in dv)}")

print("\nOutliers (>8 ms between GetBuffer calls): phases = wait for signal | ready->running | running->GetBuffer")
rel_ts = sorted(ts for ts, t, _ in rel if t == RT)
for t_cur, v in sorted(iv, key=lambda x: -x[1])[:12]:
    if v <= 8000: break
    t_prev = t_cur - v
    # end of previous cycle: last ReleaseBuffer at/before t_prev+small
    j = bisect.bisect_right(rel_ts, t_prev + 200) - 1
    t_rel = rel_ts[j] if j >= 0 else t_prev
    ri = [x for x in rdy_to_me if t_rel <= x[0] <= t_cur]
    ci = [x for x in cs_me if t_rel <= x[0] <= t_cur]
    if ri and ci:
        tr, c0 = ri[0], ci[-1] if False else next((c for c in ci if c[0] >= ri[0][0]), ci[-1])
        print(f"  t={t_cur/1e6:9.4f}s gap={v/1000:5.1f} ms | signal wait {(tr[0]-t_rel)/1000:5.1f} ms (readied by {tr[1]} tid {tr[2]}, inDPC={tr[4]}) | "
              f"ready->run {(c0[0]-tr[0])/1000:5.1f} ms on cpu {c0[5]} (prio {c0[1]}, preempted {c0[3]}) | run->GetBuffer {(t_cur-c0[0])/1000:5.1f} ms")
    else:
        print(f"  t={t_cur/1e6:9.4f}s gap={v/1000:5.1f} ms | ready events={len(ri)} cswitch={len(ci)} (incomplete)")

# ---- second level: the audiodg thread that signals our event
AT = 42692
print("\n=== audiodg thread", AT, "around the biggest outliers ===")
dpcs = []
with open("sched.txt", encoding="utf-8", errors="replace") as f:
    for line in f:
        s = line.lstrip()
        if s.startswith("DPC,"):
            p = [x.strip() for x in s.split(",", 5)]
            if len(p) >= 6 and p[1] != "TimeStamp":
                try: dpcs.append((int(p[1]), int(p[2]), p[3], p[5]))
                except ValueError: pass
dpcs.sort()
dpc_ts = [d[0] for d in dpcs]
ready_at = sorted((ts, rproc, rtid_r, cpu, indpc) for ts, rproc, rtid_r, _p, rtid, cpu, indpc in ready if rtid == AT)
rat_ts = [x[0] for x in ready_at]
cs_at = sorted((ts, np_, w, oldp, oldt, cpu) for ts, _np, nt, np_, w, oldp, oldt, cpu in csw if nt == AT)
csat_ts = [x[0] for x in cs_at]

# overall: how late is audiodg itself once readied?
lat = []
for ts, *_ in ready_at:
    i = bisect.bisect_left(csat_ts, ts)
    if i < len(csat_ts): lat.append(csat_ts[i] - ts)
lat.sort()
if lat:
    print(f"audiodg thread ready->running: n={len(lat)} p50={lat[len(lat)//2]} us p99={lat[int(.99*len(lat))]} us max={lat[-1]} us")
# who readies audiodg?
who = collections.Counter((r[1].split('(')[0].strip(), r[4]) for r in ready_at)
print("readied by (process, inDPC):", who.most_common(6))

for t_cur, v in sorted(iv, key=lambda x: -x[1])[:6]:
    if v <= 8000: break
    t0, t1 = t_cur - v, t_cur
    print(f"\n-- outlier t={t_cur/1e6:.4f}s gap={v/1000:.1f} ms; window events for audiodg tid {AT}:")
    for x in ready_at[bisect.bisect_left(rat_ts, t0 - 3000): bisect.bisect_right(rat_ts, t1 + 200)][:8]:
        print(f"   ready  @{(x[0]-t0)/1000:7.2f} ms  readied by {x[1]} tid {x[2]} cpu {x[3]} inDPC={x[4]}")
    for x in cs_at[bisect.bisect_left(csat_ts, t0 - 3000): bisect.bisect_right(csat_ts, t1 + 200)][:8]:
        print(f"   switch @{(x[0]-t0)/1000:7.2f} ms  cpu {x[5]} prio {x[1]} waitTime {x[2]} (preempted {x[3]})")
    near = [d for d in dpcs[bisect.bisect_left(dpc_ts, t0): bisect.bisect_right(dpc_ts, t1)] if d[1] >= 150]
    print(f"   DPCs >=150 us in window: {len(near)}; longest 4: " + "; ".join(f"{d[1]}us {d[3][:48]}" for d in sorted(near, key=lambda d: -d[1])[:4]))

# ---- is the wake-up cadence of audiodg tied to the 15.625 ms system tick?
wk = [rat_ts[i] - rat_ts[i - 1] for i in range(1, len(rat_ts))]
big = sorted(w for w in wk if w > 8000)
print("\n=== audiodg wake-up intervals ===")
print(f"n={len(wk)}, >8 ms: {len(big)}; values (ms): {[round(w/1000,1) for w in big]}")
print("in 14.0-17.0 ms (one 15.625 ms tick):", sum(1 for w in big if 14000 <= w <= 17000), "| in 8-14 ms:", sum(1 for w in big if w < 14000))
