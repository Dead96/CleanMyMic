# CleanMyMic virtual microphone driver (experimental)

A virtual audio device ("CleanMyMic Microphone") so that call apps can use the cleaned voice without VB-Audio Virtual Cable.
**Status: prototype, not installable on a normal PC.** It runs only in a test-signed Windows VM. Shipping it needs a paid
signing path (EV certificate + Microsoft attestation signing); until then VB-Cable stays the supported route.

## Origin and licence
Derived from Microsoft's *Simple Audio Sample Device Driver*
(`microsoft/Windows-driver-samples`, folder `audio/simpleaudiosample`, upstream commit `d49bb7d72f3651952b2b6e4ad28d14fe2247eb69`,
fetched 2026-11-26). That code is under the **Microsoft Public License (MS-PL)**, see `LICENSE-MS-PL.txt`: files taken from the
sample keep their MS-PL headers and any modified version of them stays MS-PL. The rest of this repository is MIT; this `driver/`
folder is the exception and is MS-PL as a whole.

## Plan (design notes in `../docs/driver-design.md`)
1. Build the unmodified sample with VS 2022 + WDK 10.0.26100 (toolchain check).
2. Hyper-V VM (Windows 11, Secure Boot off, `bcdedit /set testsigning on`, a checkpoint before every install): install it as a
   root-enumerated device, rename the endpoints, record the sample's test tone.
3. Loopback inside the driver: what the render endpoint receives is what the capture endpoint delivers (as VB-Cable does), so
   the engine needs no change: it already renders to a WASAPI endpoint with its drift controller.
4. Decision gate: keep the driver only if it measurably beats CABLE Output (see `docs/results.md`).

## Status (2026-11-26)
Steps 1-3 are done in the VM; step 4 (the decision) is open.
- **Loopback works** (`Source/Main/loopback.h`, hooked in `minwavertstream.cpp`): the render stream's data (48 kHz / 16-bit / stereo)
  goes into a 0.68 s ring and the capture stream (48 kHz / 32-bit / stereo) reads it back, with a 20 ms prime and silence on
  underrun. Measured in the VM with `tools/probe/audioprobe.exe`: 440 Hz and 1500 Hz tones come back at the same level, 60 s runs
  show 0 dropouts and 0 underruns/overruns, silence returns when the playback stops, no bug check. Round-trip through the audio
  engine is about 30-50 ms (includes the 20 ms prime; `LB_PRIME_FRAMES` in `loopback.h` trades latency against glitch risk).
- Endpoints show as "Altoparlanti / Gruppo microfoni (CleanMyMic Virtual Microphone)" (the prefix is the pin type, the part in
  brackets is `DeviceDesc` in the INX). A fully custom endpoint name is not done yet.
- The driver ignores the endpoint volume/mute (it never applied them); a counter set is written to
  `HKLM\SOFTWARE\CleanMyMic\Loopback` when the capture stream stops (Underruns, Overruns, CaptureStarts).
- Not done: the real engine -> driver -> call app chain (the engine still has to pick the new endpoint), long soak (hours), a
  second capture client at the same time, sleep/resume, uninstall/upgrade path, production signing.

## Test loop (all from the host, no guest password)
The VM runs a small agent (`tools/install-agent.ps1`, once, in the guest) that executes scripts the host copies in:
```powershell
msbuild SimpleAudioSample.sln -p:Configuration=Release -p:Platform=x64      # VS 2022 MSBuild, test-signs the package
copy x64\Release\package\* stage\
Restore-VMSnapshot -VMName CleanMyMic-DriverTest -Name agent-installed -Confirm:$false   # clean guest, agent running
tools\vm-run.ps1 -Push (gci stage -File).FullName -Script tools\guest-setup.ps1 -ScriptArgs '-Step 2'
tools\vm-run.ps1 -Push tools\probe\audioprobe.exe -Command 'C:\driver-test\audioprobe.exe loop CleanMyMic CleanMyMic 440 0.5'
```
Needs the host account in the "Hyper-V Administrators" group. Restoring the checkpoint before each install avoids stale endpoint
names and driver-store ties. `InfVerif.dll` is missing from the WDK install, so MSBuild prints an INF-verification error; the
package is still produced and signed.
