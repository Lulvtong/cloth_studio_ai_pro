#include <chrono>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "csp/cache.h"
#include "csp/gpu.h"
#include "csp/json.h"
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

bool run_self_test() {
    bool ok = true;
    ok = run_protocol_tests() && ok;
    if (ok) std::cout << "[PASS] protocol: frame header, CRC32, UTF-8 JSON, corruption rejection\n";
    ok = run_solver_and_cache_tests() && ok;
    return ok;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc <= 1) {
        print_help();
        return 0;
    }
    bool version = false, self_test = false, probe = false, cuda_test = false, opencl_test = false;
    std::string ipc, token, log_dir = "logs", backend = "auto";
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--version") version = true;
        else if (a == "--help" || a == "-h") { print_help(); return 0; }
        else if (a == "--self-test") self_test = true;
        else if (a == "--probe-gpu") probe = true;
        else if (a == "--cuda-self-test") cuda_test = true;
        else if (a == "--opencl-self-test") opencl_test = true;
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
