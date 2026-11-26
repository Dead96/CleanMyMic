# Virtual-microphone driver: design, status and decision (prototype in a VM; parked)

Goal: a virtual audio device so that call apps can use the cleaned voice without VB-Audio Virtual Cable (no third-party licence,
installed by our own installer, our own name). The code and its notes live in `driver/` (see `driver/README.md` for the build and
test loop). **State on 2026-11-26: working prototype in a test VM, not signed for production, decision about keeping it open.**

## What changed from the first plan
| First plan | What was built |
|---|---|
| Base: SysVAD, strip to one capture pin | Base: Microsoft's *Simple Audio Sample* (MS-PL), kept whole (virtual speaker + virtual microphone array) |
| Data path: engine writes into shared memory, the driver's capture stream reads it | **Internal loopback**: the speaker endpoint's stream feeds the microphone endpoint's stream inside the driver. The engine is unchanged: it already renders to a WASAPI endpoint with its drift controller |
| Capture only | Render + capture (the render side is what the engine writes to, as it does with CABLE Input) |

## Status (all measured in a Hyper-V Windows 11 VM, test-signed, Secure Boot off)
- Builds with VS 2022 + WDK 10.0.26100 and test-signs the package. (VS 2026 does not work: the WDK build tasks are `.17.0.dll`.)
- Installs as a root-enumerated device (`ROOT\SimpleAudioSample`); endpoints appear as "Altoparlanti / Gruppo microfoni (CleanMyMic
  Virtual Microphone)" on an Italian Windows (the part before the brackets is the pin type, the one in brackets is `DeviceDesc`).
- **Loopback** (`driver/Source/Main/loopback.h`): 0.68 s ring, 20 ms prime, silence on underrun, ring emptied when the render stream
  stops. A 440 Hz and a 1500 Hz tone come back at the same level (-9.0 dBFS rms for a 0.5 amplitude tone), 60 s runs show 0
  dropouts and 0 underruns/overruns, silence returns when playback stops, no bug check. Round trip through the audio engine
  about 30-50 ms (includes the 20 ms prime; `LB_PRIME_FRAMES` trades latency against glitch risk).
- Test tooling: a guest agent driven from the host (no guest password), a WASAPI play/record probe (`driver/tools/probe`).
- Not done: engine -> driver -> call app chain (the engine must pick the new endpoint, and the on-demand microphone logic must watch
  the new device), long soak (hours), two capture clients at once, sleep/resume, upgrade/uninstall path, custom endpoint name,
  endpoint volume/mute (the sample never applied them), production signing.

## Docker
- A container shares the host kernel, so a kernel audio driver can only be loaded by a real Windows kernel: a container cannot be
  where the driver runs or is tested, and a Linux container cannot build it. A Windows container could only compile it.
- For one developer the WDK on the host is simpler; a build container only makes sense later for CI (GitHub `windows-latest`
  runners ship Visual Studio, and the WDK can be installed there).

## Signing and distribution (the real blocker)
- Today the package is signed with a self-made test certificate (`WDKTestCert`). Windows 10/11 x64 only loads kernel drivers whose
  signature chains to a Microsoft root: a self-signed certificate, even installed as trusted, ends in device error 52. It works
  only with test signing on and Secure Boot off, which is acceptable for a developer VM and not for users.
- Production needs Microsoft **attestation signing** through the Partner Center hardware dashboard, which needs an **EV code
  signing certificate** (Microsoft's documentation; Azure Trusted Signing is reported not to replace it for drivers). Prices found
  (resellers, not official, to be confirmed): Sectigo about 290-500 USD/year, DigiCert about 620-690 USD/year, SSL.com sole
  proprietor from about 249 USD/year; new certificates are capped at roughly 458 days. No Microsoft fee for the programme was found.
  Attestation signing covers Windows 10/11 desktop only and cannot be published through Windows Update (that needs WHCP).
- Installing it needs administrator rights, so the installer (per-user today) would need an elevated driver-install step, plus an
  uninstall/upgrade path.
- VB-Cable cannot be bundled with other products without a separate agreement with VB-Audio (their licensing page), so the own
  driver is also the only route to a self-contained installer.

## Decision gate
The driver is worth keeping only if it measurably beats CABLE Output on latency and stability, and the signing cost is accepted.
Known numbers: CABLE Output capture is fixed at 10 ms and its input minimum period is 2.7 ms; the observed pauses come from
`audiodg` scheduling, not from VB-Cable (see `docs/results.md`), so the expected latency gain is small. The value is mostly the
self-contained installer and branding. **Until the signing budget exists the driver stays an experiment and VB-Cable remains the
supported path.**

## Next steps if it is resumed
1. Make the engine render to the new endpoint (name match) and the on-demand microphone follow it; test the whole chain in the VM
   with a recorded call-like signal.
2. Soak (hours), two simultaneous capture clients, sleep/resume, driver upgrade and removal.
3. Custom endpoint names; decide on volume/mute behaviour.
4. Buy the EV certificate, register in Partner Center, attestation-sign, test on a real PC with Secure Boot, add the elevated driver
   step and the uninstaller to the installer.
