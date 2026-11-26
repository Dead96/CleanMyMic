# Generates local test speech with the Windows speech synthesizer (SAPI): 48 kHz, 16-bit, mono WAV files in data\test\.
# No personal data: the text is fixed. data\ is git-ignored. Run from a normal PowerShell:
#   powershell -NoProfile -File tools\make_test_speech.ps1
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "data\test"
New-Item -ItemType Directory -Force $out | Out-Null
Add-Type -AssemblyName System.Speech

$texts = @(
  "The quick brown fox jumps over the lazy dog. A noisy room makes it hard to hear what people are saying, so the filter should keep the voice and remove everything else.",
  "Please call Stella and ask her to bring these things with her from the store: six spoons of fresh snow peas, five thick slabs of blue cheese, and maybe a snack for her brother Bob.",
  "When the sunlight strikes raindrops in the air, they act as a prism and form a rainbow. The rainbow is a division of white light into many beautiful colors."
)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = $synth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo }
"Installed voices:"; $voices | ForEach-Object { "  {0} ({1})" -f $_.Name, $_.Culture }
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)

$i = 0
foreach ($v in $voices | Select-Object -First 2) {
    foreach ($t in $texts) {
        $i++
        $path = Join-Path $out ("speech_{0}_{1}.wav" -f ($v.Name -replace '[^A-Za-z0-9]', ''), $i)
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $s.SelectVoice($v.Name)
        $s.SetOutputToWaveFile($path, $fmt)
        $s.Speak($t)
        $s.Dispose()
        "wrote {0} ({1} KB)" -f $path, [math]::Round((Get-Item $path).Length / 1KB)
    }
}
