/*++

CleanMyMic virtual microphone: internal loopback (MS-PL, derived from the Microsoft Simple Audio Sample).

What the render (speaker) stream consumes becomes what the capture (microphone) stream produces. The speaker takes
48 kHz / 16-bit / stereo, the microphone gives 48 kHz / 32-bit / stereo, so the only processing is a 16 -> 32 bit widening.

Both streams are timed by the same kernel clock at 48 kHz, so there is no drift to correct; the ring only absorbs the phase and
jitter between the two (each stream advances in notification-sized steps at its own phase).

Rules (all code here runs at DISPATCH_LEVEL, so it stays in non-paged code and uses integers only):
  * Underrun   -> the missing frames are zeros, never old data; the reader then waits until LB_PRIME_FRAMES are buffered again.
  * Render stop-> the ring is emptied, so the microphone goes silent instead of replaying anything.
  * Capture start / after an underrun -> read position = write position (discard the backlog), then re-prime.
  * Overrun    -> the oldest frames are dropped.
Lock order: a stream's m_PositionSpinLock first, then g_Lb.lock. g_Lb.lock is never held while taking anything else.
g_Lb.lock is a static zero-initialised KSPIN_LOCK, which is a valid unlocked spin lock.

--*/

#ifndef _CLEANMYMIC_LOOPBACK_H_
#define _CLEANMYMIC_LOOPBACK_H_

#pragma code_seg()

#define LB_FRAMES        32768      // ring size in frames (power of two): 0.68 s
#define LB_MASK          (LB_FRAMES - 1)
#define LB_PRIME_FRAMES  960        // 20 ms: buffered before the microphone starts to play (tune here if it glitches)

typedef struct _LOOPBACK_STATE
{
    KSPIN_LOCK  Lock;
    ULONGLONG   Written;            // frames ever written by the render stream
    ULONGLONG   Read;               // frames ever read (or skipped) by the capture stream
    BOOLEAN     Primed;
    ULONG       Underruns;
    ULONG       Overruns;
    ULONG       Resyncs;
    SHORT       Ring[LB_FRAMES * 2];  // interleaved L,R 16-bit
} LOOPBACK_STATE;

static LOOPBACK_STATE g_Lb;

// Render side: copy `Bytes` of 16-bit stereo from the DMA buffer (starting at `Offset`, wrapping at `DmaSize`) into the ring.
static VOID LbRenderWrite(_In_reads_bytes_(DmaSize) const BYTE* Dma, _In_ ULONG DmaSize, _In_ ULONG Offset, _In_ ULONG Bytes)
{
    KIRQL irql;

    if (Dma == NULL || DmaSize == 0)
    {
        return;
    }

    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    while (Bytes >= 4)
    {
        ULONG run = min(Bytes, DmaSize - Offset);
        const SHORT* src = (const SHORT*)(Dma + Offset);
        ULONG frames = run / 4;
        if (frames == 0)
        {
            break;      // buffer not frame aligned: nothing sensible to do
        }
        for (ULONG i = 0; i < frames; i++)
        {
            ULONG slot = (ULONG)(g_Lb.Written & LB_MASK);
            g_Lb.Ring[2 * slot] = src[2 * i];
            g_Lb.Ring[2 * slot + 1] = src[2 * i + 1];
            g_Lb.Written++;
        }
        Offset = (Offset + frames * 4) % DmaSize;
        Bytes -= frames * 4;
    }
    if (g_Lb.Primed && (g_Lb.Written - g_Lb.Read) > (LB_FRAMES - 64))
    {
        // The reader fell far behind: drop the oldest audio.
        g_Lb.Read = g_Lb.Written - LB_PRIME_FRAMES;
        g_Lb.Overruns++;
    }
    KeReleaseSpinLock(&g_Lb.Lock, irql);
}

// Render stream stopped: nothing may be replayed afterwards.
static VOID LbRenderStopped()
{
    KIRQL irql;
    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    g_Lb.Read = g_Lb.Written;
    g_Lb.Primed = FALSE;
    KeReleaseSpinLock(&g_Lb.Lock, irql);
}

// Capture stream goes to RUN: start from "now", with silence until the ring has been primed.
static VOID LbCaptureStarted()
{
    KIRQL irql;
    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    g_Lb.Read = g_Lb.Written;
    g_Lb.Primed = FALSE;
    g_Lb.Resyncs++;
    KeReleaseSpinLock(&g_Lb.Lock, irql);
}

// Capture stream stopped: with no reader the ring just wraps, which is not an overrun.
static VOID LbCaptureStopped()
{
    KIRQL irql;
    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    g_Lb.Read = g_Lb.Written;
    g_Lb.Primed = FALSE;
    KeReleaseSpinLock(&g_Lb.Lock, irql);
}

// Capture side: fill `Bytes` of the 32-bit stereo DMA buffer (starting at `Offset`, wrapping at `DmaSize`) from the ring.
// `Convert` is FALSE when the stream format is not the expected 32-bit stereo: then only silence is written.
static VOID LbCaptureRead(_Out_writes_bytes_(DmaSize) BYTE* Dma, _In_ ULONG DmaSize, _In_ ULONG Offset, _In_ ULONG Bytes,
                          _In_ BOOLEAN Convert)
{
    KIRQL irql;

    if (Dma == NULL || DmaSize == 0)
    {
        return;
    }

    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    while (Bytes > 0)
    {
        ULONG run = min(Bytes, DmaSize - Offset);
        ULONG frames = run / 8;
        INT32* dst = (INT32*)(Dma + Offset);

        if (frames == 0)
        {
            // Not frame aligned (should not happen): fill the remainder with zeros and stop.
            RtlZeroMemory(Dma + Offset, run);
            Offset = (Offset + run) % DmaSize;
            Bytes -= run;
            continue;
        }

        if (!g_Lb.Primed && (g_Lb.Written - g_Lb.Read) >= LB_PRIME_FRAMES)
        {
            g_Lb.Primed = TRUE;
        }

        ULONG take = 0;
        if (Convert && g_Lb.Primed)
        {
            ULONGLONG avail = g_Lb.Written - g_Lb.Read;
            take = (avail < frames) ? (ULONG)avail : frames;
            for (ULONG i = 0; i < take; i++)
            {
                ULONG slot = (ULONG)(g_Lb.Read & LB_MASK);
                dst[2 * i] = ((INT32)g_Lb.Ring[2 * slot]) << 16;
                dst[2 * i + 1] = ((INT32)g_Lb.Ring[2 * slot + 1]) << 16;
                g_Lb.Read++;
            }
            if (take < frames)
            {
                // Underrun: silence for the rest, discard the backlog, wait for the ring to refill.
                g_Lb.Underruns++;
                g_Lb.Primed = FALSE;
                g_Lb.Read = g_Lb.Written;
            }
        }
        if (take < frames)
        {
            RtlZeroMemory(dst + 2 * take, (frames - take) * 8);
        }
        Offset = (Offset + frames * 8) % DmaSize;
        Bytes -= frames * 8;
    }
    KeReleaseSpinLock(&g_Lb.Lock, irql);
}

// Writes the counters to HKLM\SOFTWARE\CleanMyMic\Loopback so a test can read them. PASSIVE_LEVEL only.
static VOID LbPublishStats()
{
    ULONG underruns, overruns, resyncs, written;
    KIRQL irql;

    if (KeGetCurrentIrql() != PASSIVE_LEVEL)
    {
        return;
    }

    KeAcquireSpinLock(&g_Lb.Lock, &irql);
    underruns = g_Lb.Underruns;
    overruns = g_Lb.Overruns;
    resyncs = g_Lb.Resyncs;
    written = (ULONG)g_Lb.Written;
    KeReleaseSpinLock(&g_Lb.Lock, irql);

    RtlCreateRegistryKey(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic");
    RtlCreateRegistryKey(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic\\Loopback");
    RtlWriteRegistryValue(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic\\Loopback", L"Underruns", REG_DWORD, &underruns, sizeof(ULONG));
    RtlWriteRegistryValue(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic\\Loopback", L"Overruns", REG_DWORD, &overruns, sizeof(ULONG));
    RtlWriteRegistryValue(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic\\Loopback", L"CaptureStarts", REG_DWORD, &resyncs, sizeof(ULONG));
    RtlWriteRegistryValue(RTL_REGISTRY_ABSOLUTE, L"\\Registry\\Machine\\SOFTWARE\\CleanMyMic\\Loopback", L"FramesWrittenLow32", REG_DWORD, &written, sizeof(ULONG));
}

#endif // _CLEANMYMIC_LOOPBACK_H_
