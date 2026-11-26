# CleanMyMic 0.1.0 — first public release (draft for the GitHub release page)

Real-time, local microphone cleanup for Windows 11. Your microphone goes through CleanMyMic and into a virtual microphone, so Meet,
Teams, Discord and other apps hear the cleaned voice. CPU only (about 1% of one core), nothing is recorded, uploaded or measured.

## What it does
- **Noise cancellation** with DeepFilterNet3 (full strength), switched on and off from the tray icon or with **Ctrl+Alt+M**.
- **Voice filter (experimental, optional):** lowers other people's voices when you are not the one speaking. You record a short
  sample of your voice once; it stays on your PC and can be deleted from the menu. The speaker model is **not** included: the app
  downloads it only if you ask, and checks it.
- **Interface in English, Italian, German, French and Spanish**: follows the Windows language, changeable from the tray.
- **The microphone is opened only while an app is using the virtual microphone**, so it is not captured (and a Bluetooth headset
  is not forced into call mode) when nobody is listening. Settings are remembered in `%APPDATA%\CleanMyMic\settings.json`.
- **Installer** (about 32 MB, per user, no administrator rights): English, Italian, German, French and Spanish, optional "start with
  Windows" and desktop shortcut. Uninstalling keeps your settings and voiceprint unless you choose to delete them
  (`/DELETEUSERDATA` for a silent uninstall).

## You also need
**[VB-Audio Virtual Cable](https://vb-audio.com/Cable/)** (not included). Free for personal use as donationware; a professional or
company use needs a licence from VB-Audio. After installing it, choose **CABLE Output** as the microphone in your call app and
switch the app's own noise suppression off.

## Known limits (please read)
- Windows 11 only. Tested on one laptop; a Bluetooth headset in call mode adds its own delay before the audio reaches the PC.
- Measured on that laptop: about 100 ms from the microphone's capture timestamp to an app reading CABLE Output with the filter off,
  about 30 ms more with a filter mode on (`docs/results.md`).
- The voice filter is a gate, not a separation model: it cannot remove a voice that overlaps yours, and the first moment of
  someone else's sentence can still pass. In offline tests about 2% of your own speech was attenuated against a goal of 1% or less;
  it has not been validated in real calls yet.
- The installer is **not code-signed**, so Windows SmartScreen may warn ("More info" > "Run anyway").
- Verified on a clean Windows VM: installs, starts, uninstalls. Not verified on a real second PC.
- The experimental own virtual-microphone driver in `driver/` is **not part of this release**: it only loads on a Windows test machine
  with test signing on.

## Privacy
Everything runs on your computer. The only network access is the optional download of the voice-filter model, on request.
