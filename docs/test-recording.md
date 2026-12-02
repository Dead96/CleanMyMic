# Test recording (opt-in, local only)

Real calls showed problems the offline tests cannot reproduce (the voice filter closing on the user's own voice, the user being
attenuated just after someone else spoke). To tune the filter on a real situation, the tray menu has **Record test audio...**.

## What it writes

Everything goes into `%APPDATA%\CleanMyMic\recordings\` and nowhere else; nothing is sent over the network. One recording makes
three files, all named `tap_<unix time>_...`:

| File | Content |
|---|---|
| `_raw.wav` | the microphone as the engine receives it (48 kHz, mono, 16 bit), before any processing |
| `_out.wav` | what goes to CABLE Input: noise-cancelled and with the voice filter's gain applied (delayed by the 1440-sample enhancer latency relative to `_raw`) |
| `_events.csv` | `t_s` (seconds since the start), `kind` (`start`, `cancellation`, `gate_on`, `hop`, `stats`), and for every voice-filter decision (`hop`, four per second) the score, the level, whether it was closed and its gain; every 5 s a `stats` row with the capture/underrun counters |

It starts only after a confirmation box (it records every voice the microphone picks up, so anyone nearby must agree), stops
by itself after 10 minutes (about 115 MB), when you click the menu item again, or when the audio engine restarts. *Delete test
recordings* in the same menu removes only these files. The tray tooltip shows the elapsed time while it records.

## Suggested 5-minute protocol (with the other person's consent)

Make sure **Noise cancellation is ON** and the voice filter is on (the menu shows them checked). Use the headset you use in calls,
and let the other person sit where they usually do. Note the segment times on paper (or a phone timer) after clicking *Record*:

| Time | What happens |
|---|---|
| 0:00 - 0:45 | you alone, reading aloud at your normal call volume |
| 0:45 - 1:30 | the other person alone, talking normally from their usual spot (you silent) |
| 1:30 - 2:30 | alternating: short question and answer, you and them, as in a real conversation |
| 2:30 - 3:15 | both talking at the same time (this is the case the filter cannot separate: it only measures what is lost) |
| 3:15 - 4:00 | nobody talks; keyboard, a chair, a door |
| 4:00 - 5:00 | you alone again, speaking more quietly than usual |

Then click *Stop test recording*. With the times, the files can be replayed through the engine offline (`raw` in, the same
filter on) to measure, per segment, how much of your voice is lost, how much of theirs gets through, and how fast the gate
recovers after they stop. That is the data the softer, faster gate needs.

The recordings contain real voices: keep them out of the repository (`data/` and `%APPDATA%` are not versioned) and delete them
when the tuning is done.
