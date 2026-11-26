# "CleanMyMic Microphone" virtual driver - design and plan (not started: nothing installed, no driver code yet)

Goal: one capture endpoint "CleanMyMic Microphone" fed by the engine through shared memory, replacing VB-Cable's
CABLE Input -> CABLE Output pair. Scope of the first prototype: **capture only** (no render endpoint).

## What Docker can and cannot do here
- A container shares the host kernel. A kernel audio driver can only be loaded by a real Windows kernel, so **a container
  can never be the place where the driver runs or is tested**. A Linux container cannot build it at all.
- It can at most **compile** the driver: a Windows container (Visual Studio Build Tools + WDK) producing the `.sys`/`.inf`/`.cat`.
  That needs Docker Desktop switched to Windows containers (the Windows containers feature, admin) and a multi-GB image.
  Docker Desktop is installed here but its daemon is not running (Linux engine pipe missing).
- Net: Docker does not remove the two hard parts (a Windows kernel to load into: Hyper-V VM; signing). For a single-developer
  project the WDK installed on the host is simpler than a Windows build container; a container only makes sense later for CI
  (GitHub `windows-latest` runners already ship Visual Studio, and the WDK can be installed there).

## Plan
1. Base: Microsoft SysVAD (Windows-driver-samples, MS-PL, file-level reciprocal licence: keep the headers, publish modified
   files; confirm the sysvad folder's licence before publishing). Strip to a single WaveRT capture pin.
2. Data path: engine (user mode) writes 48 kHz float frames into a ring in shared memory (section object created by the driver
   or an IOCTL-mapped buffer); the driver's WaveRT capture stream reads it on its own timer/position and fills the cyclic buffer.
   Clock: the driver is the master clock of the endpoint; the engine's drift controller already tracks a consumer clock.
3. Test target: Hyper-V VM (Windows 11), test-signing on, the host PC's Secure Boot / BitLocker stay untouched.
4. Decision gate (from docs/TODO.md): the driver is worth keeping only if it measurably beats CABLE Output. Known numbers:
   CABLE Output capture is fixed at 10 ms; CABLE Input min period 2.7 ms; the observed pauses come from audiodg scheduling,
   not from VB-Cable (see docs/results.md). Expected gain is small, so the real value is branding, auto-install without a
   third-party licence and no "echo" trap from CABLE Input being a default playback device.
5. Distribution: needs a signed driver. Options: EV cert + Microsoft attestation signing (paid), or ship unsigned with
   test-signing instructions (not acceptable for ordinary users). Until budget exists the driver stays an experiment and
   VB-Cable remains the supported path.

## Prerequisites that need the user (admin / UAC)
- WDK: `winget install Microsoft.WindowsWDK.10.0.26100` (needs Visual Studio with the C++ workload; several GB).
- Hyper-V feature + a Windows 11 VM (an evaluation ISO or Windows Sandbox cannot load a test-signed driver persistently).
- None of these has been done.
