// audioprobe: tiny WASAPI shared-mode test tool for the CleanMyMic virtual-microphone driver (runs in the test VM).
//
//   audioprobe list
//   audioprobe capture <capture-name-substring> <seconds> [expected-freq-hz, default 1000]
//   audioprobe play    <render-name-substring> <freq-hz> <seconds> [amplitude 0..1]
//   audioprobe loop    <render-name-substring> <capture-name-substring> <freq-hz> [amplitude 0..1]
//
// "loop" plays a tone for 3 s (after 1 s of silence) into the render endpoint while capturing 7 s from the capture endpoint, then
// reports whether the tone came back, how late, at what level, and whether the capture is silent again afterwards.
// Build: cl /nologo /O2 /MT /EHsc audioprobe.cpp ole32.lib uuid.lib  (static CRT: a clean VM has no VC++ redistributable).

#define NOMINMAX
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <functiondiscoverykeys_devpkey.h>
#include <atomic>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>
#include <vector>

static const double kPi = 3.14159265358979323846;
static const int kRate = 48000;

static double NowSec() {
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

static std::wstring Lower(std::wstring s) {
    for (auto& ch : s) ch = (wchar_t)towlower(ch);
    return s;
}

static std::wstring DevName(IMMDevice* d) {
    IPropertyStore* ps = nullptr;
    std::wstring name = L"?";
    if (SUCCEEDED(d->OpenPropertyStore(STGM_READ, &ps))) {
        PROPVARIANT v;
        PropVariantInit(&v);
        if (SUCCEEDED(ps->GetValue(PKEY_Device_FriendlyName, &v)) && v.vt == VT_LPWSTR) name = v.pwszVal;
        PropVariantClear(&v);
        ps->Release();
    }
    return name;
}

static IMMDevice* FindDevice(EDataFlow flow, const std::wstring& substr) {
    IMMDeviceEnumerator* en = nullptr;
    if (FAILED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&en)))) return nullptr;
    IMMDeviceCollection* col = nullptr;
    en->EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, &col);
    UINT n = 0;
    if (col) col->GetCount(&n);
    IMMDevice* found = nullptr;
    for (UINT i = 0; i < n && !found; i++) {
        IMMDevice* d = nullptr;
        col->Item(i, &d);
        if (d && Lower(DevName(d)).find(Lower(substr)) != std::wstring::npos) found = d;
        else if (d) d->Release();
    }
    if (col) col->Release();
    en->Release();
    return found;
}

static void ListDevices() {
    IMMDeviceEnumerator* en = nullptr;
    CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&en));
    for (int flow = 0; flow < 2; flow++) {
        IMMDeviceCollection* col = nullptr;
        en->EnumAudioEndpoints((EDataFlow)flow, DEVICE_STATE_ACTIVE, &col);
        UINT n = 0;
        col->GetCount(&n);
        for (UINT i = 0; i < n; i++) {
            IMMDevice* d = nullptr;
            col->Item(i, &d);
            wprintf(L"%s: %s\n", flow == 0 ? L"render " : L"capture", DevName(d).c_str());
            d->Release();
        }
        col->Release();
    }
    en->Release();
}

static WAVEFORMATEXTENSIBLE FloatStereo48k() {
    WAVEFORMATEXTENSIBLE w = {};
    w.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
    w.Format.nChannels = 2;
    w.Format.nSamplesPerSec = kRate;
    w.Format.wBitsPerSample = 32;
    w.Format.nBlockAlign = 8;
    w.Format.nAvgBytesPerSec = kRate * 8;
    w.Format.cbSize = 22;
    w.Samples.wValidBitsPerSample = 32;
    w.dwChannelMask = SPEAKER_FRONT_LEFT | SPEAKER_FRONT_RIGHT;
    w.SubFormat = KSDATAFORMAT_SUBTYPE_IEEE_FLOAT;
    return w;
}

static IAudioClient* OpenClient(IMMDevice* dev) {
    IAudioClient* ac = nullptr;
    if (FAILED(dev->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, (void**)&ac))) return nullptr;
    WAVEFORMATEXTENSIBLE fmt = FloatStereo48k();
    HRESULT hr = ac->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
                                1000000, 0, (WAVEFORMATEX*)&fmt, nullptr);
    if (FAILED(hr)) {
        printf("Initialize failed: 0x%08lx\n", (unsigned long)hr);
        ac->Release();
        return nullptr;
    }
    return ac;
}

struct CaptureResult {
    std::vector<float> mono;
    double firstSampleTime = 0;  // QPC-based seconds of the first captured frame
    int discontinuities = 0;
    int silentPackets = 0;
    int packets = 0;
};

static CaptureResult RunCapture(IMMDevice* dev, double seconds) {
    CaptureResult r;
    IAudioClient* ac = OpenClient(dev);
    if (!ac) return r;
    IAudioCaptureClient* cc = nullptr;
    ac->GetService(__uuidof(IAudioCaptureClient), (void**)&cc);
    ac->Start();
    double end = NowSec() + seconds;
    bool first = true;
    while (NowSec() < end) {
        UINT32 n = 0;
        cc->GetNextPacketSize(&n);
        if (n == 0) {
            Sleep(2);
            continue;
        }
        BYTE* data = nullptr;
        DWORD flags = 0;
        UINT64 qpc100 = 0;
        if (FAILED(cc->GetBuffer(&data, &n, &flags, nullptr, &qpc100))) break;
        r.packets++;
        if (flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY) r.discontinuities++;
        if (first) {
            r.firstSampleTime = (double)qpc100 / 1e7;
            first = false;
        }
        const float* f = (const float*)data;
        if (flags & AUDCLNT_BUFFERFLAGS_SILENT) {
            r.silentPackets++;
            r.mono.insert(r.mono.end(), n, 0.0f);
        } else {
            for (UINT32 i = 0; i < n; i++) r.mono.push_back(0.5f * (f[2 * i] + f[2 * i + 1]));
        }
        cc->ReleaseBuffer(n);
    }
    ac->Stop();
    cc->Release();
    ac->Release();
    return r;
}

struct RenderPlan {
    double freq = 440, amp = 0.5;
    double silenceBefore = 1.0, toneSeconds = 3.0, totalSeconds = 7.0;
};

// Plays silence, then the tone, then silence again. Records when the first/last tone frame is expected to leave the engine.
static void RunRender(IMMDevice* dev, const RenderPlan& p, std::atomic<double>* toneStart, std::atomic<double>* toneEnd) {
    IAudioClient* ac = OpenClient(dev);
    if (!ac) return;
    IAudioRenderClient* rc = nullptr;
    ac->GetService(__uuidof(IAudioRenderClient), (void**)&rc);
    UINT32 bufFrames = 0;
    ac->GetBufferSize(&bufFrames);
    ac->Start();
    const uint64_t startFrame = (uint64_t)(p.silenceBefore * kRate);
    const uint64_t endFrame = startFrame + (uint64_t)(p.toneSeconds * kRate);
    const uint64_t totalFrames = (uint64_t)(p.totalSeconds * kRate);
    uint64_t pos = 0;
    double phase = 0;
    const double step = 2 * kPi * p.freq / kRate;
    bool startedMarked = false, endedMarked = false;
    while (pos < totalFrames) {
        UINT32 pad = 0;
        ac->GetCurrentPadding(&pad);
        UINT32 avail = bufFrames - pad;
        if (avail < 240) {
            Sleep(2);
            continue;
        }
        BYTE* data = nullptr;
        if (FAILED(rc->GetBuffer(avail, &data))) break;
        float* f = (float*)data;
        for (UINT32 i = 0; i < avail; i++) {
            uint64_t idx = pos + i;
            float s = 0;
            if (idx >= startFrame && idx < endFrame) {
                s = (float)(p.amp * sin(phase));
                phase += step;
            }
            f[2 * i] = f[2 * i + 1] = s;
            if (!startedMarked && idx == startFrame) {
                toneStart->store(NowSec() + (double)(pad + i) / kRate);
                startedMarked = true;
            }
            if (!endedMarked && idx == endFrame) {
                toneEnd->store(NowSec() + (double)(pad + i) / kRate);
                endedMarked = true;
            }
        }
        rc->ReleaseBuffer(avail, 0);
        pos += avail;
    }
    Sleep(300);
    ac->Stop();
    rc->Release();
    ac->Release();
}

// Fraction of the window's energy that sits at `freq` (1.0 = pure tone), 20 ms windows.
static double ToneFraction(const float* x, size_t n, double freq, double* rmsOut) {
    double sumsq = 0;
    for (size_t i = 0; i < n; i++) sumsq += (double)x[i] * x[i];
    if (rmsOut) *rmsOut = std::sqrt(sumsq / (double)n);
    if (sumsq < 1e-12) return 0;
    double w = 2 * kPi * freq / kRate, coeff = 2 * cos(w), s0 = 0, s1 = 0, s2 = 0;
    for (size_t i = 0; i < n; i++) {
        s0 = x[i] + coeff * s1 - s2;
        s2 = s1;
        s1 = s0;
    }
    double power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
    return 2 * power / ((double)n * sumsq);
}

static double Db(double x) { return 20 * log10(std::max(x, 1e-9)); }

static void ReportToneStats(const CaptureResult& c, double freq, double amp) {
    const size_t win = 960;
    double bestFrac[3] = {0, 0, 0};
    const double freqs[3] = {freq, 1000, 2000};
    double peak = 0;
    for (float v : c.mono) peak = std::max(peak, (double)std::fabs(v));
    double maxRms = 0;
    for (size_t i = 0; i + win <= c.mono.size(); i += win) {
        double rms;
        ToneFraction(&c.mono[i], win, freq, &rms);
        if (rms > maxRms) {
            maxRms = rms;
            for (int k = 0; k < 3; k++) bestFrac[k] = ToneFraction(&c.mono[i], win, freqs[k], nullptr);
        }
    }
    printf("captured %.2f s, peak %.1f dBFS, loudest 20 ms: rms %.1f dBFS (expected for amp %.2f: %.1f dBFS)\n",
           c.mono.size() / (double)kRate, Db(peak), Db(maxRms), amp, Db(amp / std::sqrt(2.0)));
    printf("  at the loudest window the energy sits at %.0f Hz: %.0f%%, 1000 Hz: %.0f%%, 2000 Hz: %.0f%%\n", freq, bestFrac[0] * 100,
           bestFrac[1] * 100, bestFrac[2] * 100);
    printf("  packets %d, discontinuities %d, silent-flagged packets %d\n", c.packets, c.discontinuities, c.silentPackets);

    // Dropouts inside the tone: between the first and the last loud 20 ms window, count windows that are quiet or not the tone.
    long first = -1, last = -1;
    long nWin = (long)(c.mono.size() / win);
    for (long w = 0; w < nWin; w++) {
        double rms;
        ToneFraction(&c.mono[(size_t)w * win], win, freq, &rms);
        if (rms > 0.5 * maxRms) {
            if (first < 0) first = w;
            last = w;
        }
    }
    if (first >= 0) {
        long quiet = 0, notTone = 0;
        for (long w = first; w <= last; w++) {
            double rms;
            double frac = ToneFraction(&c.mono[(size_t)w * win], win, freq, &rms);
            if (rms < 0.25 * maxRms) quiet++;
            else if (frac < 0.6) notTone++;
        }
        printf("  inside the tone (%.1f s): %ld quiet 20 ms windows (dropouts), %ld windows that are not the tone\n",
               (double)(last - first + 1) * win / kRate, quiet, notTone);
    }
}

int wmain(int argc, wchar_t** argv) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    std::wstring cmd = argc > 1 ? argv[1] : L"";
    if (cmd == L"list") {
        ListDevices();
        return 0;
    }
    if (cmd == L"capture" && argc >= 4) {
        IMMDevice* d = FindDevice(eCapture, argv[2]);
        if (!d) { printf("capture device not found\n"); return 2; }
        wprintf(L"capturing from: %s\n", DevName(d).c_str());
        CaptureResult c = RunCapture(d, _wtof(argv[3]));
        ReportToneStats(c, argc >= 5 ? _wtof(argv[4]) : 1000, 0.5);
        return c.mono.empty() ? 3 : 0;
    }
    if (cmd == L"play" && argc >= 5) {
        IMMDevice* d = FindDevice(eRender, argv[2]);
        if (!d) { printf("render device not found\n"); return 2; }
        wprintf(L"playing to: %s\n", DevName(d).c_str());
        RenderPlan p;
        p.freq = _wtof(argv[3]);
        p.silenceBefore = 0;
        p.toneSeconds = _wtof(argv[4]);
        p.totalSeconds = p.toneSeconds;
        p.amp = argc >= 6 ? _wtof(argv[5]) : 0.5;
        std::atomic<double> a(0), b(0);
        RunRender(d, p, &a, &b);
        printf("done\n");
        return 0;
    }
    if (cmd == L"loop" && argc >= 5) {
        IMMDevice* rd = FindDevice(eRender, argv[2]);
        IMMDevice* cd = FindDevice(eCapture, argv[3]);
        if (!rd || !cd) { printf("device not found (render %p, capture %p)\n", (void*)rd, (void*)cd); return 2; }
        wprintf(L"render: %s\ncapture: %s\n", DevName(rd).c_str(), DevName(cd).c_str());
        RenderPlan p;
        p.freq = _wtof(argv[4]);
        p.amp = argc >= 6 ? _wtof(argv[5]) : 0.5;
        std::atomic<double> toneStart(0), toneEnd(0);
        CaptureResult cap;
        std::thread tc([&] { cap = RunCapture(cd, p.totalSeconds + 1.0); });
        Sleep(300);  // capture first, so its first frame precedes everything we play
        std::thread tr([&] { RunRender(rd, p, &toneStart, &toneEnd); });
        tr.join();
        tc.join();
        if (cap.mono.empty()) { printf("nothing captured\n"); return 3; }

        ReportToneStats(cap, p.freq, p.amp);
        const size_t win = 960;
        double onset = -1, offset = -1, rmsSum = 0;
        int rmsCnt = 0;
        double tailRms = 0;
        size_t tailN = 0;
        for (size_t i = 0; i + win <= cap.mono.size(); i += win) {
            double rms;
            double frac = ToneFraction(&cap.mono[i], win, p.freq, &rms);
            double t = cap.firstSampleTime + (double)i / kRate;
            bool tone = rms > p.amp / std::sqrt(2.0) * 0.25 && frac > 0.6;
            if (tone && onset < 0) onset = t;
            if (tone) { offset = t + (double)win / kRate; rmsSum += rms; rmsCnt++; }
            if (toneEnd.load() > 0 && t > toneEnd.load() + 1.0) { tailRms += rms * rms * win; tailN += win; }
        }
        printf("tone expected to leave the render engine at %.3f s and stop at %.3f s (QPC clock)\n", toneStart.load(), toneEnd.load());
        if (onset < 0) {
            printf("RESULT: the tone did NOT come back on the capture endpoint\n");
        } else {
            printf("RESULT: tone back on capture; onset %.0f ms after the render side, stop %.0f ms after; mean level %.1f dBFS rms\n",
                   (onset - toneStart.load()) * 1000, (offset - toneEnd.load()) * 1000, Db(rmsSum / std::max(rmsCnt, 1)));
        }
        if (tailN) printf("silence 1 s after the tone: %.1f dBFS rms (should be -inf / below -90)\n", Db(std::sqrt(tailRms / (double)tailN)));
        return 0;
    }
    printf("usage: audioprobe list | capture <name> <sec> | play <name> <hz> <sec> [amp] | loop <render-name> <capture-name> <hz> [amp]\n");
    return 1;
}
