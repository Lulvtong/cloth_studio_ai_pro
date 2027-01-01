#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>

#include "csp/cache.h"
#include "csp/dxf_spike.h"
#include "csp/float_test_gpu.h"
#include "csp/garment.h"
#include "csp/gpu.h"
#include "csp/json.h"
#include "csp/memory_info.h"
#include "csp/protocol.h"
#include "csp/server.h"
#include "csp/solver.h"
#include "csp/version.h"

namespace {

std::string json_escape(const std::string& s) {
    std::string out;
    for (char c : s) {
        if (c == '"' || c == '\\') out.push_back('\\');
        if (c == '\n') {
            out += "\\n";
            continue;
        }
        out.push_back(c);
    }
    return out;
}

void print_version() {
    std::cout << "cloth_engine " << csp::kEngineVersion << "\n"
              << "protocol " << csp::kProtocolMajor << "." << csp::kProtocolMinor << "\n"
              << "platform " << csp::platform_string() << "\n"
              << "cuda_compiled " << (csp::cuda_compiled() ? "true" : "false") << "\n"
              << "build_git " << csp::build_git_string() << "\n";
}

void print_help() {
    std::cout << "cloth_engine - Cloth Studio AI Pro independent solver\n"
              << "Usage:\n"
              << "  cloth_engine --version\n"
              << "  cloth_engine --self-test\n"
              << "  cloth_engine --probe-gpu\n"
              << "  cloth_engine --cuda-self-test\n"
              << "  cloth_engine --opencl-self-test\n"
              << "  cloth_engine --gpu-fault-self-test\n"
              << "  cloth_engine --validate-garment <document.json>\n"
              << "  cloth_engine --dxf-spike <file.dxf> [--out <result.json>] [--include-geometry]\n"
              << "  cloth_engine --ipc <channel> --token <hex> [--log-dir <dir>] [--backend auto|cpu|opencl|cuda]\n";
}

bool run_protocol_tests() {
    using namespace csp;
    Header h;
    h.msg_type = static_cast<uint16_t>(MsgType::CREATE_SCENE);
    h.flags = kFlagResponse;
    h.request_id = 42;
    h.sequence = 7;
    std::string json = "{\"type\":\"CREATE_SCENE\",\"text\":\"布料测试\",\"payload\":{\"n\":12}}";
    std::vector<uint8_t> binary(600000);
    for (size_t i = 0; i < binary.size(); ++i) binary[i] = static_cast<uint8_t>((i * 31) & 0xFF);
    auto encoded = encode_frame(h, json, binary);
    if (encoded.size() != kHeaderSize + json.size() + binary.size()) {
        std::cerr << "protocol: encoded size mismatch\n";
        return false;
    }
    Header rh;
    std::string err;
    if (!read_header_le(encoded.data(), kHeaderSize, rh, err) || rh.request_id != 42 ||
        rh.sequence != 7 || rh.json_len != json.size() || rh.binary_len != binary.size()) {
        std::cerr << "protocol: header roundtrip failed: " << err << "\n";
        return false;
    }
    RawFrame frame;
    if (!decode_body(encoded.data() + kHeaderSize, encoded.size() - kHeaderSize, rh, frame, err)) {
        std::cerr << "protocol: decode failed: " << err << "\n";
        return false;
    }
    if (std::string(frame.json_bytes.begin(), frame.json_bytes.end()) != json ||
        frame.binary != binary) {
        std::cerr << "protocol: payload roundtrip mismatch\n";
        return false;
    }
    // Corrupt CRC must be rejected.
    std::vector<uint8_t> bad = encoded;
    bad.back() ^= 0xFF;
    RawFrame bad_frame;
    if (decode_body(bad.data() + kHeaderSize, bad.size() - kHeaderSize, rh, bad_frame, err)) {
        std::cerr << "protocol: corrupted payload was accepted\n";
        return false;
    }
    // Bad magic must be rejected.
    uint8_t bad_magic[32];
    std::memcpy(bad_magic, encoded.data(), 32);
    bad_magic[0] = 'X';
    Header dummy;
    if (read_header_le(bad_magic, 32, dummy, err)) {
        std::cerr << "protocol: bad magic was accepted\n";
        return false;
    }
    // JSON roundtrip with UTF-8 and escapes.
    std::string jtext = "{\"a\": [1, 2.5, true, null, \"x\\n中\"], \"b\": {\"k\": \"v\"}}";
    auto parsed = json::Value::parse(jtext, &err);
    if (!parsed || parsed->at("b").at("k").as_string() != "v" ||
        parsed->at("a").array.size() != 5) {
        std::cerr << "protocol: json parse failed: " << err << "\n";
        return false;
    }
    return true;
}

struct TestCloth {
    csp::Scene scene;
    csp::SimConfig config;
};

TestCloth make_test_cloth(int nx, int ny) {
    TestCloth tc;
    auto& s = tc.scene;
    s.id = "self_test_cloth";
    s.topology_version = 1;
    s.rest_positions.reserve(static_cast<size_t>(nx) * ny * 3);
    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            float x = -0.5f + static_cast<float>(i) / static_cast<float>(nx - 1);
            float y = 1.0f;
            float z = 1.0f - static_cast<float>(j) / static_cast<float>(ny - 1);
            s.rest_positions.push_back(x);
            s.rest_positions.push_back(y);
            s.rest_positions.push_back(z);
        }
    }
    for (int j = 0; j < ny - 1; ++j) {
        for (int i = 0; i < nx - 1; ++i) {
            uint32_t a = static_cast<uint32_t>(j * nx + i);
            uint32_t b = a + 1;
            uint32_t c = a + static_cast<uint32_t>(nx);
            uint32_t d = c + 1;
            s.triangles.insert(s.triangles.end(), {a, c, b, b, c, d});
        }
    }
    csp::Pin pin;
    for (int i = 0; i < nx; ++i) pin.indices.push_back(static_cast<uint32_t>((ny - 1) * nx + i));
    s.pins.push_back(pin);
    tc.config.dt = 1.0 / 60.0;
    tc.config.substeps = 4;
    tc.config.iterations = 8;
    tc.config.gravity = {0.0, -9.81, 0.0};
    tc.config.damping = 0.01;
    tc.config.material.density = 0.2;
    tc.config.material.stretch_compliance = 0.0;
    tc.config.material.bend_compliance = 1e-4;
    tc.config.collision.thickness = 0.001;
    return tc;
}

bool run_opencl_self_test() {
    using namespace csp;
    TestCloth tc = make_test_cloth(33, 33);
    Solver solver;
    std::string err;
    if (!solver.init(tc.scene, tc.config, err, "opencl")) {
        std::cerr << "opencl: solver init failed: " << err << "\n";
        return false;
    }
    if (solver.backend_name() != "opencl") {
        std::cerr << "opencl: GPU backend unavailable: " << solver.backend_note() << "\n";
        return false;
    }
    const uint32_t n = tc.scene.vertex_count();
    const uint32_t top_idx = static_cast<uint32_t>((33 - 1) * 33 + 16);
    const uint32_t free_idx = 16;
    const auto rest = solver.positions_f32();
    const float top_y0 = rest[top_idx * 3 + 1];
    const float free_y0 = rest[free_idx * 3 + 1];
    std::vector<float> last;
    double step_sum = 0.0;
    for (int f = 0; f < 30; ++f) {
        if (!solver.step(err)) {
            std::cerr << "opencl: step failed: " << err << "\n";
            return false;
        }
        if (!solver.stats().gpu_used) {
            std::cerr << "opencl: GPU was not used: " << solver.backend_note() << "\n";
            return false;
        }
        step_sum += solver.stats().step_ms;
        last = solver.positions_f32();
        if (last.size() != static_cast<size_t>(n) * 3) return false;
    }
    for (float v : last) {
        if (!std::isfinite(v)) {
            std::cerr << "opencl: non-finite output\n";
            return false;
        }
    }
    if (std::fabs(last[top_idx * 3 + 1] - top_y0) > 1e-3f) {
        std::cerr << "opencl: pinned vertex moved (" << last[top_idx * 3 + 1] << ")\n";
        return false;
    }
    if (!(last[free_idx * 3 + 1] < free_y0 - 0.02f)) {
        std::cerr << "opencl: free vertex did not fall (" << last[free_idx * 3 + 1] << ")\n";
        return false;
    }
    if (solver.stats().constraint_max_error > 0.05 || !solver.stats().stable) {
        std::cerr << "opencl: unstable or excessive error (" << solver.stats().constraint_max_error
                  << ") free_y=" << last[free_idx * 3 + 1] << " top_y=" << last[top_idx * 3 + 1]
                  << " pinned_y0=" << top_y0 << " free_y0=" << free_y0 << "\n";
        return false;
    }
    std::cout << "{\"ok\":true,\"backend\":\"opencl\",\"device\":\"" << json_escape(solver.backend_note())
              << "\",\"frames\":30,\"avg_step_ms\":" << (step_sum / 30.0)
              << ",\"free_y\":" << last[free_idx * 3 + 1]
              << ",\"constraint_max_error\":" << solver.stats().constraint_max_error << "}\n";
    return true;
}

bool run_solver_and_cache_tests() {
    using namespace csp;
    TestCloth tc = make_test_cloth(13, 13);
    Solver solver;
    std::string err;
    if (!solver.init(tc.scene, tc.config, err)) {
        std::cerr << "solver: init failed: " << err << "\n";
        return false;
    }
    const auto rest = solver.positions_f32();
    const uint32_t top_idx = static_cast<uint32_t>((13 - 1) * 13 + 6);
    const float top_y0 = rest[top_idx * 3 + 1];
    const uint32_t free_idx = 6;  // bottom middle
    const float free_y0 = rest[free_idx * 3 + 1];
    std::vector<std::vector<float>> frames;
    frames.push_back(solver.positions_f32());
    const int total_frames = 20;
    for (int f = 0; f < total_frames; ++f) {
        if (!solver.step(err)) {
            std::cerr << "solver: step failed: " << err << "\n";
            return false;
        }
        const auto& p = solver.positions_f32();
        for (float v : p) {
            if (!std::isfinite(v)) {
                std::cerr << "solver: non-finite output\n";
                return false;
            }
        }
        frames.push_back(p);
    }
    const auto& finalp = solver.positions_f32();
    if (std::fabs(finalp[top_idx * 3 + 1] - top_y0) > 1e-5f) {
        std::cerr << "solver: pinned vertex moved unexpectedly\n";
        return false;
    }
    if (!(finalp[free_idx * 3 + 1] < free_y0 - 0.02f)) {
        std::cerr << "solver: free vertex did not fall under gravity (y="
                  << finalp[free_idx * 3 + 1] << ", y0=" << free_y0 << ")\n";
        return false;
    }
    if (!solver.stats().stable || solver.stats().constraint_max_error > 0.05) {
        std::cerr << "solver: unstable or excessive constraint error ("
                  << solver.stats().constraint_max_error << ")\n";
        return false;
    }
    std::cout << "[PASS] solver: 20 frames, free y " << free_y0 << " -> " << finalp[free_idx * 3 + 1]
              << ", max constraint error " << solver.stats().constraint_max_error << "\n";

    // Determinism: second solver run produces identical final frame.
    Solver solver2;
    if (!solver2.init(tc.scene, tc.config, err)) return false;
    for (int f = 0; f < total_frames; ++f) {
        if (!solver2.step(err)) return false;
    }
    const auto& p2 = solver2.positions_f32();
    for (size_t i = 0; i < p2.size(); ++i) {
        if (std::fabs(p2[i] - finalp[i]) > 1e-6f) {
            std::cerr << "solver: non-deterministic output at component " << i << "\n";
            return false;
        }
    }
    std::cout << "[PASS] solver: deterministic repeat run\n";

    // Cache roundtrip in a temp directory.
    namespace fs = std::filesystem;
    fs::path dir = fs::temp_directory_path() / "cloth_studio_ai_pro_selftest";
    std::error_code ec;
    fs::remove_all(dir, ec);
    fs::create_directories(dir, ec);
    fs::path cache_path = dir / "frames.cspc";
    cache::CacheHeader h;
    h.engine_version = kEngineVersion;
    h.topology_version = 1;
    h.vertex_count = solver.vertex_count();
    h.triangle_count = solver.triangle_count();
    h.frame_start = 0;
    h.frame_count = static_cast<uint32_t>(frames.size());
    h.frame_rate_num = 60;
    h.frame_rate_den = 1;
    h.frame_bytes = h.vertex_count * 3 * 4;
    h.params_sha256 = cache::sha256("self-test-params");
    cache::CacheWriter writer;
    if (!writer.open(cache_path, h, false, err)) {
        std::cerr << "cache: open writer failed: " << err << "\n";
        return false;
    }
    for (size_t i = 0; i < frames.size(); ++i) {
        if (!writer.add_frame(static_cast<int32_t>(i), static_cast<double>(i) / 60.0, frames[i], err)) {
            std::cerr << "cache: add_frame failed: " << err << "\n";
            return false;
        }
    }
    if (!writer.finalize(err)) {
        std::cerr << "cache: finalize failed: " << err << "\n";
        return false;
    }
    cache::CacheReader reader;
    if (!reader.open(cache_path, err)) {
        std::cerr << "cache: open reader failed: " << err << "\n";
        return false;
    }
    for (int idx : {0, 7, 20}) {
        std::vector<float> got;
        double t = 0.0;
        if (!reader.read_frame(idx, got, t, err) || got.size() != frames[idx].size()) {
            std::cerr << "cache: read_frame(" << idx << ") failed: " << err << "\n";
            return false;
        }
        for (size_t k = 0; k < got.size(); ++k) {
            if (got[k] != frames[idx][k]) {
                std::cerr << "cache: frame mismatch at " << idx << "/" << k << "\n";
                return false;
            }
        }
    }
    if (reader.has_frame(999)) {
        std::cerr << "cache: phantom frame 999 present\n";
        return false;
    }
    std::cout << "[PASS] cache: 21 frames written, random reads (0,7,20) exact, CRC verified\n";

    // Incomplete writer must not produce final file or .done marker.
    fs::path aborted = dir / "aborted.cspc";
    cache::CacheHeader h2 = h;
    h2.frame_count = 2;
    cache::CacheWriter w2;
    if (!w2.open(aborted, h2, false, err)) return false;
    if (!w2.add_frame(0, 0.0, frames[0], err)) return false;
    w2.abort();
    if (fs::exists(aborted) || fs::exists(fs::path(aborted.string() + ".done"))) {
        std::cerr << "cache: aborted write produced final artifact\n";
        return false;
    }
    cache::CacheReader r2;
    if (r2.open(aborted, err)) {
        std::cerr << "cache: aborted cache unexpectedly readable\n";
        return false;
    }
    std::cout << "[PASS] cache: aborted write leaves only .tmp, not readable cache\n";
    fs::remove_all(dir, ec);
    return true;
}

bool run_garment_spike_tests() {
    using namespace csp;
    const char* doc_text = R"JSON({
      "schema":"csp.garment/v1","garment_id":"selftest","name":"selftest","mode":"pro",
      "topology_version":0,
      "units":{"length":"m","mass":"kg","time":"s"},
      "body":{"body_id":"body_selftest"},
      "fabrics":[{"fabric_id":"cotton","params":{"density_kg_m2":0.2,"stretch_compliance":0.0,
        "bend_compliance":0.0001,"friction":0.3,"thickness_m":0.001}}],
      "pieces":[{"piece_id":"front","fabric_id":"cotton","pattern":{
        "outline":[[0,0],[1,0],[1,1],[0,1]],"seam_allowance_m":0.01}}],
      "seams":[],"pins":[],"trims":[],
      "simulation":{"backend":"auto","dt":0.0166667,"substeps":4,"iterations":8,
        "gravity":[0,0,-9.81],"damping":0.01,"self_collision":false,"self_thickness_m":0.0,
        "collision_iterations":2,"collision_thickness_m":0.001,"rollback_on_unstable":true}
    })JSON";
    auto gr = garment::validate_document_text(doc_text);
    if (!gr.ok) {
        std::cerr << "garment: selftest document rejected: " << gr.errors[0].path << ": "
                  << gr.errors[0].message << "\n";
        return false;
    }
    // Rectangle 1x1 with a 0.5x0.5 hole (CW): net area 0.75, 8 triangles expected.
    std::vector<garment::Point2> outline = {{0, 0}, {1, 0}, {1, 1}, {0, 1}};
    std::vector<std::vector<garment::Point2>> holes = {{{0.25, 0.25}, {0.25, 0.75}, {0.75, 0.75}, {0.75, 0.25}}};
    auto tri = garment::triangulate_polygon_with_holes(outline, holes);
    if (!tri.ok || tri.triangles.size() != 24 || std::fabs(tri.area_triangulated_m2 - 0.75) > 1e-9) {
        std::cerr << "garment: hole triangulation spike failed: " << tri.error
                  << " tris=" << tri.triangles.size() / 3 << " area=" << tri.area_triangulated_m2 << "\n";
        return false;
    }
    if (std::fabs(tri.area_error_m2) > 1e-9 || tri.min_angle_deg <= 10.0) {
        std::cerr << "garment: spike polygon quality check failed, min_angle=" << tri.min_angle_deg
                  << " area_err=" << tri.area_error_m2 << "\n";
        return false;
    }
    std::cout << "[PASS] garment: v1 schema selftest ok; DXF/CDT spike 8 triangles, area 0.75 m2, min angle "
              << tri.min_angle_deg << " deg, flips=" << tri.flips << "\n";
    return true;
}

struct GpuRunResult {
    std::vector<float> pos;
    bool fallback = false;
    bool last_gpu_used = false;
    bool stable = true;
    std::string backend;
    std::string note;
};

bool run_mock_gpu_scenario(const TestCloth& tc, int frames, bool fast_paths,
                           csp::FloatCpuGpuBackend::Stage fault_stage, int fail_after_steps, int call_in_step,
                           bool arm_fault, GpuRunResult& out) {
    using namespace csp;
    auto backend = std::make_unique<FloatCpuGpuBackend>();
    backend->set_fast_paths_enabled(fast_paths);
    if (arm_fault) backend->arm_fault(fault_stage, fail_after_steps, call_in_step);
    Solver solver;
    std::string err;
    if (!solver.init_with_gpu_backend(tc.scene, tc.config, std::move(backend), err)) return false;
    for (int f = 0; f < frames; ++f) {
        if (!solver.step(err)) return false;
        out.last_gpu_used = solver.stats().gpu_used;
    }
    out.pos = solver.positions_f32();
    out.fallback = (solver.backend_name() == "cpu");
    out.backend = solver.backend_name();
    out.note = solver.backend_note();
    out.stable = solver.stats().stable;
    return true;
}

double max_abs_diff(const std::vector<float>& a, const std::vector<float>& b) {
    if (a.size() != b.size()) return 1e300;
    double m = 0.0;
    for (size_t i = 0; i < a.size(); ++i) m = std::max(m, std::fabs(static_cast<double>(a[i]) - b[i]));
    return m;
}

bool run_gpu_backend_tests() {
    using namespace csp;
    TestCloth tc = make_test_cloth(9, 9);
    std::string err;

    // 1) Fast-path call accounting + happy path.
    {
        auto backend = std::make_unique<FloatCpuGpuBackend>();
        FloatCpuGpuBackend* mock = backend.get();
        Solver solver;
        if (!solver.init_with_gpu_backend(tc.scene, tc.config, std::move(backend), err)) {
            std::cerr << "gpu-test: init failed: " << err << "\n";
            return false;
        }
        if (solver.backend_name() != "opencl" || solver.backend_note().find("FloatCpuGpuBackend") == std::string::npos) {
            std::cerr << "gpu-test: unexpected backend " << solver.backend_name() << " note=" << solver.backend_note() << "\n";
            return false;
        }
        if (!solver.step(err) || !solver.stats().gpu_used) {
            std::cerr << "gpu-test: first mock GPU step failed: " << err << "\n";
            return false;
        }
        const int substeps = tc.config.substeps;
        const int iters = tc.config.iterations;
        const bool counts_ok =
            mock->method_calls(FloatCpuGpuBackend::Stage::UploadState) == 1 &&
            mock->method_calls(FloatCpuGpuBackend::Stage::DownloadCollisionState) == substeps &&
            mock->method_calls(FloatCpuGpuBackend::Stage::UploadPositions) == substeps &&
            mock->method_calls(FloatCpuGpuBackend::Stage::DownloadVelocities) == substeps &&
            mock->method_calls(FloatCpuGpuBackend::Stage::UploadVelocities) == substeps - 1 &&
            mock->method_calls(FloatCpuGpuBackend::Stage::SolveConstraints) == substeps * iters &&
            mock->method_calls(FloatCpuGpuBackend::Stage::DownloadState) == 0 &&
            mock->method_calls(FloatCpuGpuBackend::Stage::UploadMotion) == 0;
        if (!counts_ok) {
            std::cerr << "gpu-test: partial-transfer call counts unexpected:"
                      << " dc=" << mock->method_calls(FloatCpuGpuBackend::Stage::DownloadCollisionState)
                      << " dv=" << mock->method_calls(FloatCpuGpuBackend::Stage::DownloadVelocities)
                      << " uv=" << mock->method_calls(FloatCpuGpuBackend::Stage::UploadVelocities)
                      << " ds=" << mock->method_calls(FloatCpuGpuBackend::Stage::DownloadState)
                      << " um=" << mock->method_calls(FloatCpuGpuBackend::Stage::UploadMotion) << "\n";
            return false;
        }
        std::cout << "[PASS] gpu-transfer: per step " << substeps << " substeps use 2-buffer collision read + vel-only sync; "
                  << "full-state calls DownloadState=0 UploadMotion=0\n";
    }

    // 2) Mock float32 GPU pipeline vs CPU reference stability / closeness.
    {
        TestCloth cmp = make_test_cloth(13, 13);
        GpuRunResult gr;
        if (!run_mock_gpu_scenario(cmp, 30, true, FloatCpuGpuBackend::Stage::None, 0, 1, false, gr)) {
            std::cerr << "gpu-test: mock semantic scenario failed\n";
            return false;
        }
        Solver cpu;
        if (!cpu.init(cmp.scene, cmp.config, err, "cpu")) return false;
        for (int f = 0; f < 30; ++f) if (!cpu.step(err)) return false;
        const double diff = max_abs_diff(gr.pos, cpu.positions_f32());
        for (float v : gr.pos) {
            if (!std::isfinite(v)) { std::cerr << "gpu-test: mock GPU produced non-finite position\n"; return false; }
        }
        if (diff > 0.05) {
            std::cerr << "gpu-test: float32 GPU pipeline diverges from CPU reference: max_abs=" << diff << " m\n";
            return false;
        }
        std::cout << "[PASS] gpu-semantics: float32 reference pipeline vs CPU 30 frames max_abs_diff=" << diff
                  << " m (tolerance 0.05 m)\n";
    }

    // 3) Runtime fault injection: fail in step 3 after two successful mock-GPU steps.
    // Every stage must restore step-start state and produce the same CPU-completed
    // step as the earliest failure (UploadState at step start).
    const FloatCpuGpuBackend::Stage fast_stages[] = {
        FloatCpuGpuBackend::Stage::UploadState, FloatCpuGpuBackend::Stage::Predict,
        FloatCpuGpuBackend::Stage::ResetLambdas, FloatCpuGpuBackend::Stage::SolveConstraints,
        FloatCpuGpuBackend::Stage::DownloadCollisionState, FloatCpuGpuBackend::Stage::UploadPositions,
        FloatCpuGpuBackend::Stage::DownloadVelocities, FloatCpuGpuBackend::Stage::UploadVelocities};
    const FloatCpuGpuBackend::Stage legacy_stages[] = {FloatCpuGpuBackend::Stage::DownloadState,
                                                       FloatCpuGpuBackend::Stage::UploadMotion};
    std::vector<float> ref_after_fail;
    std::vector<float> ref_after_next;
    double worst_fail_diff = 0.0, worst_next_diff = 0.0;
    int case_count = 0;
    auto check_case = [&](FloatCpuGpuBackend::Stage stage, bool fast_paths) -> bool {
        GpuRunResult fail_res, next_res;
        if (!run_mock_gpu_scenario(tc, 3, fast_paths, stage, 2, 1, true, fail_res) ||
            !run_mock_gpu_scenario(tc, 4, fast_paths, stage, 2, 1, true, next_res)) {
            std::cerr << "gpu-fault: scenario failed for " << FloatCpuGpuBackend::stage_name(stage) << "\n";
            return false;
        }
        const std::string stage_name = FloatCpuGpuBackend::stage_name(stage);
        if (!fail_res.fallback || fail_res.last_gpu_used || fail_res.backend != "cpu" ||
            fail_res.note.find("fell back to CPU") == std::string::npos ||
            fail_res.note.find(stage_name) == std::string::npos || !fail_res.stable) {
            std::cerr << "gpu-fault: fallback contract failed for " << stage_name << ": backend="
                      << fail_res.backend << " gpu_used=" << fail_res.last_gpu_used << " note="
                      << fail_res.note << "\n";
            return false;
        }
        if (!next_res.fallback || next_res.backend != "cpu" || next_res.last_gpu_used || !next_res.stable) {
            std::cerr << "gpu-fault: post-fallback CPU step failed for " << stage_name << "\n";
            return false;
        }
        if (ref_after_fail.empty()) {
            ref_after_fail = fail_res.pos;
            ref_after_next = next_res.pos;
        } else {
            worst_fail_diff = std::max(worst_fail_diff, max_abs_diff(ref_after_fail, fail_res.pos));
            worst_next_diff = std::max(worst_next_diff, max_abs_diff(ref_after_next, next_res.pos));
        }
        ++case_count;
        return true;
    };
    for (auto stage : fast_stages) if (!check_case(stage, true)) return false;
    for (auto stage : legacy_stages) if (!check_case(stage, false)) return false;
    if (worst_fail_diff > 1e-5 || worst_next_diff > 1e-5) {
        std::cerr << "gpu-fault: restored-step mismatch across stages fail_step=" << worst_fail_diff
                  << " next_step=" << worst_next_diff << "\n";
        return false;
    }
    std::cout << "[PASS] gpu-fault: " << case_count << " stages injected in step 3; all restore and match CPU continuation (max diff "
              << worst_fail_diff << ")\n";

    // 4) First-step fault injection must equal the pure CPU first step from the same initial state.
    {
        Solver cpu;
        if (!cpu.init(tc.scene, tc.config, err, "cpu") || !cpu.step(err)) return false;
        const std::vector<float> cpu1 = cpu.positions_f32();
        const FloatCpuGpuBackend::Stage first_step_stages[] = {
            FloatCpuGpuBackend::Stage::UploadState, FloatCpuGpuBackend::Stage::Predict,
            FloatCpuGpuBackend::Stage::SolveConstraints, FloatCpuGpuBackend::Stage::UploadPositions,
            FloatCpuGpuBackend::Stage::UploadVelocities};
        double worst = 0.0;
        for (auto stage : first_step_stages) {
            GpuRunResult res;
            if (!run_mock_gpu_scenario(tc, 1, true, stage, 0, 1, true, res)) return false;
            if (!res.fallback || res.last_gpu_used) {
                std::cerr << "gpu-fault: first-step fallback missing for " << FloatCpuGpuBackend::stage_name(stage) << "\n";
                return false;
            }
            worst = std::max(worst, max_abs_diff(cpu1, res.pos));
        }
        if (worst > 1e-6) {
            std::cerr << "gpu-fault: first-step fallback differs from pure CPU: " << worst << "\n";
            return false;
        }
        std::cout << "[PASS] gpu-fault: first-step fallback equals pure CPU (max diff " << worst << ")\n";
    }

    // 5) Backend init failure keeps init successful and runs CPU.
    {
        auto backend = std::make_unique<FloatCpuGpuBackend>();
        backend->set_fail_init(true);
        Solver solver;
        if (!solver.init_with_gpu_backend(tc.scene, tc.config, std::move(backend), err)) return false;
        if (solver.backend_name() != "cpu" || solver.backend_note().find("injected fault at init") == std::string::npos) {
            std::cerr << "gpu-fault: init failure note/backend unexpected: " << solver.backend_name() << " / "
                      << solver.backend_note() << "\n";
            return false;
        }
        if (!solver.step(err) || solver.stats().gpu_used || !solver.stats().stable) {
            std::cerr << "gpu-fault: CPU step after init failure failed: " << err << "\n";
            return false;
        }
        std::cout << "[PASS] gpu-fault: backend init failure falls back to CPU without failing init\n";
    }
    return true;
}

bool run_memory_info_test() {
    const csp::ProcessMemoryInfo info = csp::sample_process_memory();
#if defined(__linux__) || defined(_WIN32)
    if (!info.has_rss || !info.has_peak || !(info.rss_mb > 0.0) ||
        info.peak_mb < info.rss_mb - 1e-6) {
        std::cerr << "memory: process RSS probe failed (rss=" << info.rss_mb
                  << ", peak=" << info.peak_mb << ")\n";
        return false;
    }
    std::cout << "[PASS] memory: rss=" << info.rss_mb << " MiB, peak=" << info.peak_mb << " MiB\n";
    return true;
#else
    // Unsupported platform: probe failure is reported as null by the protocol,
    // never as a simulation error.
    (void)info;
    std::cout << "[PASS] memory: platform probe unavailable (null fields allowed)\n";
    return true;
#endif
}

bool run_self_test() {
    bool ok = true;
    ok = run_protocol_tests() && ok;
    if (ok) std::cout << "[PASS] protocol: frame header, CRC32, UTF-8 JSON, corruption rejection\n";
    ok = run_memory_info_test() && ok;
    ok = run_solver_and_cache_tests() && ok;
    ok = run_gpu_backend_tests() && ok;
    ok = run_garment_spike_tests() && ok;
    return ok;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc <= 1) {
        print_help();
        return 0;
    }
    bool version = false, self_test = false, probe = false, cuda_test = false, opencl_test = false;
    bool gpu_fault_test = false, include_geometry = false;
    std::string ipc, token, log_dir = "logs", backend = "auto";
    std::string validate_garment_path, dxf_spike_path, out_path;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--version") version = true;
        else if (a == "--help" || a == "-h") { print_help(); return 0; }
        else if (a == "--self-test") self_test = true;
        else if (a == "--probe-gpu") probe = true;
        else if (a == "--cuda-self-test") cuda_test = true;
        else if (a == "--opencl-self-test") opencl_test = true;
        else if (a == "--gpu-fault-self-test") gpu_fault_test = true;
        else if (a == "--validate-garment" && i + 1 < argc) validate_garment_path = argv[++i];
        else if (a == "--dxf-spike" && i + 1 < argc) dxf_spike_path = argv[++i];
        else if (a == "--out" && i + 1 < argc) out_path = argv[++i];
        else if (a == "--include-geometry") include_geometry = true;
        else if (a == "--ipc" && i + 1 < argc) ipc = argv[++i];
        else if (a == "--token" && i + 1 < argc) token = argv[++i];
        else if (a == "--log-dir" && i + 1 < argc) log_dir = argv[++i];
        else if (a == "--backend" && i + 1 < argc) backend = argv[++i];
        else {
            std::cerr << "unknown or incomplete argument: " << a << "\n";
            print_help();
            return 64;
        }
    }
    if (version) {
        print_version();
        return 0;
    }
    if (self_test) {
        bool ok = run_self_test();
        std::cout << (ok ? "SELF_TEST_OK\n" : "SELF_TEST_FAILED\n");
        return ok ? 0 : 1;
    }
    if (probe) {
        auto r = csp::gpu::probe_gpu();
        std::cout << "{\"cuda_compiled\":" << (r.cuda_compiled ? "true" : "false")
                  << ",\"available\":" << (r.available ? "true" : "false")
                  << ",\"error\":\"" << json_escape(r.error) << "\",\"devices\":[";
        for (size_t i = 0; i < r.devices.size(); ++i) {
            const auto& d = r.devices[i];
            if (i) std::cout << ",";
            std::cout << "{\"index\":" << d.index << ",\"name\":\"" << json_escape(d.name)
                      << "\",\"backend\":\"" << d.backend << "\",\"compute_capability\":\""
                      << d.compute_capability << "\",\"vram_total_mb\":" << d.vram_total_mb
                      << ",\"vram_free_mb\":" << d.vram_free_mb << ",\"driver_version\":\""
                      << d.driver_version << "\",\"cuda_runtime\":\"" << d.cuda_runtime << "\"}";
        }
        std::cout << "]}\n";
        if (!r.available) {
            std::cerr << "GPU probe failed: " << (r.error.empty() ? "no CUDA device" : r.error) << "\n";
            return 3;
        }
        return 0;
    }
    if (cuda_test) {
        auto r = csp::gpu::cuda_self_test();
        std::cout << "{\"ok\":" << (r.ok ? "true" : "false")
                  << ",\"cuda_compiled\":" << (r.cuda_compiled ? "true" : "false")
                  << ",\"max_abs_error\":" << r.max_abs_error << ",\"detail\":\""
                  << json_escape(r.detail) << "\",\"error\":\"" << json_escape(r.error) << "\"}\n";
        if (!r.ok) {
            std::cerr << "CUDA self-test failed: " << (r.error.empty() ? r.detail : r.error) << "\n";
            return 3;
        }
        return 0;
    }
    if (opencl_test) {
        bool ok = run_opencl_self_test();
        if (!ok) return 3;
        return 0;
    }
    if (gpu_fault_test) {
        bool ok = run_gpu_backend_tests();
        std::cout << (ok ? "GPU_FAULT_SELF_TEST_OK\n" : "GPU_FAULT_SELF_TEST_FAILED\n");
        return ok ? 0 : 1;
    }
    if (!validate_garment_path.empty()) {
        std::ifstream in(validate_garment_path, std::ios::binary);
        if (!in) {
            std::cerr << "cannot open garment document: " << validate_garment_path << "\n";
            return 2;
        }
        std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        const auto result = csp::garment::validate_document_text(text);
        std::cout << csp::garment::validation_result_to_json(result).dump(2) << "\n";
        return result.ok ? 0 : 2;
    }
    if (!dxf_spike_path.empty()) {
        std::ifstream in(dxf_spike_path, std::ios::binary);
        if (!in) {
            std::cerr << "cannot open DXF file: " << dxf_spike_path << "\n";
            return 2;
        }
        std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        const auto parsed = csp::garment::parse_dxf_subset(text);
        const csp::json::Value out = csp::garment::dxf_spike_to_json(parsed, include_geometry);
        const std::string dumped = out.dump(2);
        if (!out_path.empty()) {
            std::ofstream f(out_path, std::ios::binary);
            if (!f) {
                std::cerr << "cannot write DXF spike output: " << out_path << "\n";
                return 2;
            }
            f << dumped << "\n";
        } else {
            std::cout << dumped << "\n";
        }
        return parsed.ok && out.at("triangulation_ok").as_bool() ? 0 : 2;
    }
    if (!ipc.empty()) {
        if (token.empty()) {
            std::cerr << "--token is required for --ipc mode\n";
            return 64;
        }
        if (backend != "auto" && backend != "cpu" && backend != "cuda" && backend != "opencl") {
            std::cerr << "unsupported backend: " << backend << "\n";
            return 64;
        }
        csp::server::ServerOptions opts;
        opts.channel = ipc;
        opts.token = token;
        opts.log_dir = log_dir;
        opts.backend = backend;
        return csp::server::run_server(opts);
    }
    print_help();
    return 0;
}
