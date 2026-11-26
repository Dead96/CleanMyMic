//! Small Windows helpers: QPC timestamps (same clock as Python's `time.perf_counter`) and MMCSS.

use std::sync::OnceLock;

#[cfg(windows)]
mod imp {
    use super::*;
    use windows::core::w;
    use windows::Win32::System::Performance::{QueryPerformanceCounter, QueryPerformanceFrequency};
    use windows::Win32::System::Threading::{
        AvSetMmThreadCharacteristicsW, GetCurrentProcess, GetCurrentThread, GetProcessInformation, ProcessPowerThrottling,
        SetPriorityClass, SetProcessInformation, SetThreadPriority, ABOVE_NORMAL_PRIORITY_CLASS,
        PROCESS_POWER_THROTTLING_CURRENT_VERSION, PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
        PROCESS_POWER_THROTTLING_STATE, THREAD_PRIORITY_HIGHEST,
    };

    static FREQ: OnceLock<f64> = OnceLock::new();

    pub fn qpc_seconds() -> f64 {
        let f = *FREQ.get_or_init(|| {
            let mut f = 0i64;
            unsafe { QueryPerformanceFrequency(&mut f).ok() };
            f.max(1) as f64
        });
        let mut c = 0i64;
        unsafe { QueryPerformanceCounter(&mut c).ok() };
        c as f64 / f
    }

    /// Above-normal priority class and an explicit opt-out from power throttling (EcoQoS / efficiency mode) for this
    /// process. Returns (priority set, throttling opt-out set).
    pub fn boost_process() -> (bool, bool) {
        unsafe {
            let h = GetCurrentProcess();
            let prio = SetPriorityClass(h, ABOVE_NORMAL_PRIORITY_CLASS).is_ok();
            let st = PROCESS_POWER_THROTTLING_STATE {
                Version: PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                ControlMask: PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                StateMask: 0, // control bit set, state bit clear = never throttle
            };
            let eco = SetProcessInformation(
                h,
                ProcessPowerThrottling,
                &st as *const _ as *const std::ffi::c_void,
                std::mem::size_of::<PROCESS_POWER_THROTTLING_STATE>() as u32,
            )
            .is_ok();
            (prio, eco)
        }
    }

    /// (ControlMask, StateMask) currently configured for this process, to verify `boost_process`.
    pub fn throttling_state() -> Option<(u32, u32)> {
        unsafe {
            let mut st = PROCESS_POWER_THROTTLING_STATE {
                Version: PROCESS_POWER_THROTTLING_CURRENT_VERSION, // required on input for the query
                ControlMask: 0,
                StateMask: 0,
            };
            GetProcessInformation(
                GetCurrentProcess(),
                ProcessPowerThrottling,
                &mut st as *mut _ as *mut std::ffi::c_void,
                std::mem::size_of::<PROCESS_POWER_THROTTLING_STATE>() as u32,
            )
            .ok()?;
            Some((st.ControlMask, st.StateMask))
        }
    }

    /// MMCSS "Pro Audio" registration + higher thread priority for the calling thread.
    pub fn prepare_audio_thread() -> (bool, bool) {
        unsafe {
            let mut idx = 0u32;
            let mmcss = AvSetMmThreadCharacteristicsW(w!("Pro Audio"), &mut idx).is_ok();
            let prio = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST).is_ok();
            (mmcss, prio)
        }
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn qpc_seconds() -> f64 {
        0.0
    }
    pub fn prepare_audio_thread() -> (bool, bool) {
        (false, false)
    }
    pub fn boost_process() -> (bool, bool) {
        (false, false)
    }
    pub fn throttling_state() -> Option<(u32, u32)> {
        None
    }
}

pub use imp::{boost_process, prepare_audio_thread, qpc_seconds, throttling_state};

/// Runs `boost_process` once per process; returns what it achieved.
pub fn boost_process_once() -> (bool, bool) {
    static DONE: OnceLock<(bool, bool)> = OnceLock::new();
    *DONE.get_or_init(boost_process)
}
