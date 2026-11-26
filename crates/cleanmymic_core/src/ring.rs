//! Single-producer / single-consumer float ring buffer (lock-free).
//!
//! Exactly one thread may call `write`, exactly one thread may call `read`. The counters grow
//! monotonically (wrapping on usize); the index is `counter % capacity`.

use std::cell::UnsafeCell;
use std::sync::atomic::{AtomicUsize, Ordering};

pub struct Ring {
    buf: Box<[UnsafeCell<f32>]>,
    cap: usize,
    w: AtomicUsize,
    r: AtomicUsize,
}

// SAFETY: SPSC contract: the producer only touches the region [r+avail .. r+cap) and the consumer only
// [r .. w); the atomics publish ownership of regions with Release/Acquire ordering.
unsafe impl Sync for Ring {}
unsafe impl Send for Ring {}

impl Ring {
    pub fn new(capacity: usize) -> Self {
        assert!(capacity > 0);
        let buf: Vec<UnsafeCell<f32>> = (0..capacity).map(|_| UnsafeCell::new(0.0)).collect();
        Ring { buf: buf.into_boxed_slice(), cap: capacity, w: AtomicUsize::new(0), r: AtomicUsize::new(0) }
    }

    pub fn capacity(&self) -> usize {
        self.cap
    }

    pub fn available(&self) -> usize {
        self.w.load(Ordering::Acquire).wrapping_sub(self.r.load(Ordering::Acquire))
    }

    pub fn space(&self) -> usize {
        self.cap - self.available()
    }

    fn base(&self) -> *mut f32 {
        // UnsafeCell<f32> is repr(transparent) over f32.
        self.buf.as_ptr() as *mut f32
    }

    /// Producer side: write as many samples as fit; returns how many were written.
    pub fn write(&self, x: &[f32]) -> usize {
        let w = self.w.load(Ordering::Relaxed);
        let r = self.r.load(Ordering::Acquire);
        let space = self.cap - w.wrapping_sub(r);
        let n = x.len().min(space);
        if n == 0 {
            return 0;
        }
        let i = w % self.cap;
        let first = n.min(self.cap - i);
        // SAFETY: the region [w, w+n) is exclusively owned by the producer (not yet published).
        unsafe {
            std::ptr::copy_nonoverlapping(x.as_ptr(), self.base().add(i), first);
            if n > first {
                std::ptr::copy_nonoverlapping(x.as_ptr().add(first), self.base(), n - first);
            }
        }
        self.w.store(w.wrapping_add(n), Ordering::Release);
        n
    }

    /// Consumer side: read up to `out.len()` samples; returns how many were read.
    pub fn read(&self, out: &mut [f32]) -> usize {
        let r = self.r.load(Ordering::Relaxed);
        let w = self.w.load(Ordering::Acquire);
        let avail = w.wrapping_sub(r);
        let n = out.len().min(avail);
        if n == 0 {
            return 0;
        }
        let i = r % self.cap;
        let first = n.min(self.cap - i);
        // SAFETY: the region [r, r+n) was published by the producer and is exclusively owned by the consumer.
        unsafe {
            std::ptr::copy_nonoverlapping(self.base().add(i), out.as_mut_ptr(), first);
            if n > first {
                std::ptr::copy_nonoverlapping(self.base(), out.as_mut_ptr().add(first), n - first);
            }
        }
        self.r.store(r.wrapping_add(n), Ordering::Release);
        n
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wraparound_and_order() {
        let r = Ring::new(10);
        let a: Vec<f32> = (0..7).map(|v| v as f32).collect();
        assert_eq!(r.write(&a), 7);
        let mut o = [0.0f32; 5];
        assert_eq!(r.read(&mut o), 5);
        assert_eq!(o, [0.0, 1.0, 2.0, 3.0, 4.0]);
        let b: Vec<f32> = (7..14).map(|v| v as f32).collect();
        assert_eq!(r.write(&b), 7); // wraps
        let mut o = [0.0f32; 9];
        assert_eq!(r.read(&mut o), 9);
        assert_eq!(o, [5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0]);
        assert_eq!(r.available(), 0);
    }

    #[test]
    fn overflow_is_partial() {
        let r = Ring::new(4);
        assert_eq!(r.write(&[1.0; 6]), 4);
        assert_eq!(r.write(&[1.0; 1]), 0);
        let mut o = [0.0f32; 10];
        assert_eq!(r.read(&mut o), 4);
    }

    #[test]
    fn threaded_stream_is_lossless_and_ordered() {
        use std::sync::Arc;
        let ring = Arc::new(Ring::new(256));
        let prod = ring.clone();
        let total = 200_000usize;
        let t = std::thread::spawn(move || {
            let mut next = 0usize;
            while next < total {
                let n = (total - next).min(37);
                let chunk: Vec<f32> = (next..next + n).map(|v| v as f32).collect();
                let w = prod.write(&chunk);
                next += w;
                if w == 0 {
                    std::thread::yield_now();
                }
            }
        });
        let mut got = 0usize;
        let mut buf = [0.0f32; 53];
        while got < total {
            let n = ring.read(&mut buf);
            for (k, v) in buf[..n].iter().enumerate() {
                assert_eq!(*v, (got + k) as f32);
            }
            got += n;
            if n == 0 {
                std::thread::yield_now();
            }
        }
        t.join().unwrap();
    }
}
