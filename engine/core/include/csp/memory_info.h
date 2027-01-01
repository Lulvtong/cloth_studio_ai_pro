#pragma once

namespace csp {

// Process memory snapshot for the running engine process only (not Blender).
// RSS/peak values are in MiB. A field is false when the platform probe failed
// or is unsupported; failures never affect simulation.
struct ProcessMemoryInfo {
    bool has_rss = false;
    double rss_mb = 0.0;
    bool has_peak = false;
    double peak_mb = 0.0;
};

ProcessMemoryInfo sample_process_memory();

}  // namespace csp
