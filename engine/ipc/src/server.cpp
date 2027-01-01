#include "csp/server.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <thread>

#include "csp/cache.h"
#include "csp/gpu.h"
#include "csp/json.h"
#include "csp/memory_info.h"
#include "csp/protocol.h"
#include "csp/solver.h"
#include "csp/transport.h"
#include "csp/version.h"

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

namespace csp::server {
namespace {

using json::Value;
using Clock = std::chrono::steady_clock;

std::string hex_encode(const uint8_t* data, size_t len) {
    static const char* kHex = "0123456789abcdef";
    std::string out;
    out.reserve(len * 2);
    for (size_t i = 0; i < len; ++i) {
        out.push_back(kHex[(data[i] >> 4) & 0xF]);
        out.push_back(kHex[data[i] & 0xF]);
    }
    return out;
}

double round_memory_mb(double value) {
    return std::round(value * 1000.0) / 1000.0;
}

json::Value memory_info_to_json(const ProcessMemoryInfo& info) {
    json::Value out = json::Value::make_object();
    out["rss_mb"] = info.has_rss ? json::Value(round_memory_mb(info.rss_mb)) : json::Value(nullptr);
    out["peak_rss_mb"] = info.has_peak ? json::Value(round_memory_mb(info.peak_mb)) : json::Value(nullptr);
    return out;
}

std::string config_canonical_json(const SimConfig& c) {
    Value root = Value::make_object();
    root["dt"] = c.dt;
    root["substeps"] = c.substeps;
    root["iterations"] = c.iterations;
    Value g = Value::make_array();
    g.array.push_back(c.gravity.x);
    g.array.push_back(c.gravity.y);
    g.array.push_back(c.gravity.z);
    root["gravity"] = g;
    root["damping"] = c.damping;
    root["preview_every"] = c.preview_every;
    root["seed"] = static_cast<uint64_t>(c.seed);
    Value m = Value::make_object();
    m["density"] = c.material.density;
    m["stretch_compliance"] = c.material.stretch_compliance;
    m["bend_compliance"] = c.material.bend_compliance;
    m["shear_compliance"] = c.material.shear_compliance;
    m["anisotropic"] = c.material.anisotropic;
    m["warp_compliance"] = c.material.warp_compliance;
    m["weft_compliance"] = c.material.weft_compliance;
    Value wd = Value::make_array();
    wd.array.push_back(c.material.warp_dir.x);
    wd.array.push_back(c.material.warp_dir.y);
    wd.array.push_back(c.material.warp_dir.z);
    m["warp_dir"] = wd;
    m["damping"] = c.material.damping;
    m["friction"] = c.material.friction;
    m["thickness"] = c.material.thickness;
    root["material"] = m;
    Value col = Value::make_object();
    col["thickness"] = c.collision.thickness;
    col["iterations"] = c.collision.iterations;
    col["self_collision"] = c.collision.self_collision;
    root["collision"] = col;
    return root.dump();
}

class Logger {
public:
    explicit Logger(const std::string& dir) {
        std::error_code ec;
        std::filesystem::path d = dir.empty() ? std::filesystem::path("logs") : std::filesystem::path(dir);
        std::filesystem::create_directories(d, ec);
#ifdef _WIN32
        int pid = _getpid();
#else
        int pid = static_cast<int>(getpid());
#endif
        file_.open(d / ("cloth_engine_" + std::to_string(pid) + ".log"), std::ios::out | std::ios::app);
    }

    void log(const std::string& level, const std::string& msg) {
        auto now = std::chrono::system_clock::now();
        auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count();
        std::ostringstream oss;
        oss << "[" << ms << "][" << level << "] " << msg << "\n";
        if (file_.is_open()) {
            file_ << oss.str();
            file_.flush();
        }
    }

private:
    std::ofstream file_;
};

bool get_number(const Value& obj, const std::string& key, double minv, double maxv, double& out,
                bool required, std::string& err) {
    if (!obj.is_object() || !obj.contains(key)) {
        if (required) {
            err = "missing field '" + key + "'";
            return false;
        }
        return true;
    }
    const Value& v = obj.at(key);
    if (!v.is_number() || !std::isfinite(v.number)) {
        err = "field '" + key + "' must be a finite number";
        return false;
    }
    if (v.number < minv || v.number > maxv) {
        err = "field '" + key + "' out of range [" + std::to_string(minv) + ", " +
              std::to_string(maxv) + "]";
        return false;
    }
    out = v.number;
    return true;
}

bool get_int(const Value& obj, const std::string& key, int minv, int maxv, int& out, bool required,
             int def, std::string& err) {
    if (!obj.is_object() || !obj.contains(key)) {
        if (required) {
            err = "missing field '" + key + "'";
            return false;
        }
        out = def;
        return true;
    }
    const Value& v = obj.at(key);
    if (!v.is_number() || !std::isfinite(v.number) || std::floor(v.number) != v.number ||
        v.number < minv || v.number > maxv) {
        err = "field '" + key + "' must be an integer in range [" + std::to_string(minv) + ", " +
              std::to_string(maxv) + "]";
        return false;
    }
    out = static_cast<int>(v.number);
    return true;
}

bool get_vec3_from_value(const Value& v, Vec3& out, std::string& err) {
    if (!v.is_array() || v.array.size() != 3 || !v.array[0].is_number() ||
        !v.array[1].is_number() || !v.array[2].is_number()) {
        err = "expected a 3-element numeric array";
        return false;
    }
    out = Vec3{v.array[0].number, v.array[1].number, v.array[2].number};
    if (!is_finite(out)) {
        err = "vector contains non-finite value";
        return false;
    }
    return true;
}

bool test_gpu_sim_enabled() {
    const char* v = std::getenv("CSP_TEST_GPU_SIM");
    return v && std::string(v) == "1";
}

class Server {
public:
    explicit Server(const ServerOptions& opts) : opts_(opts), log_(opts.log_dir) {}

    int run() {
        choose_backend();
        log_.log("INFO", "engine " + std::string(kEngineVersion) + " starting, channel=" + opts_.channel +
                                   " requested_backend=" + opts_.backend + " active_backend=" +
                                   active_backend_ + " cuda_compiled=" +
                                   (cuda_compiled() ? "1" : "0"));
        if (!backend_warning_.empty()) log_.log("WARN", backend_warning_);
        std::string err;
        transport_ = ipc::server_accept(opts_.channel, opts_.handshake_timeout_ms, err);
        if (!transport_) {
            log_.log("ERROR", "IPC accept failed: " + err);
            return 2;
        }
        log_.log("INFO", "client connected");

        RawFrame hello;
        ipc::ReadStatus st = transport_->read_message(hello, opts_.handshake_timeout_ms, err);
        if (st != ipc::ReadStatus::Message) {
            log_.log("ERROR", "handshake read failed: " + err);
            return 2;
        }
        std::string perr;
        auto env = Value::parse(std::string(hello.json_bytes.begin(), hello.json_bytes.end()), &perr);
        if (!env || !env->is_object() || env->at("type").as_string() != "HELLO") {
            send_error(hello.header.request_id, "E_INVALID_MESSAGE", "first message must be HELLO",
                       "restart the engine through the plugin");
            return 2;
        }
        if (hello.header.protocol_major != kProtocolMajor) {
            send_error(hello.header.request_id, "E_PROTOCOL_VERSION",
                       "unsupported protocol major version " + std::to_string(hello.header.protocol_major),
                       "use matching plugin and engine versions");
            return 2;
        }
        const Value& hp = env->at("payload");
        const std::string token = hp.at("session_token").as_string();
        if (!opts_.token.empty() && token != opts_.token) {
            send_error(hello.header.request_id, "E_AUTH_TOKEN", "session token mismatch",
                       "restart the engine from the plugin");
            return 2;
        }
        send_capabilities(hello.header.request_id);
        state_ = "CONNECTED";
        send_state("handshake");
        log_.log("INFO", "handshake ok, capabilities sent");

        while (!quit_ && connected_ && transport_) {
            // Drain every already-queued control message BEFORE advancing physics.
            // A solver step can take tens of milliseconds (or more with heavy
            // collision settings). Reading and acknowledging input first means a
            // GRAB or collider-transform update is ACKed immediately and is applied
            // to the very next step instead of waiting behind a full step (which
            // made dragging/dragging the character feel "half a beat late").
            bool connection_lost = false;
            bool handled_input = false;
            auto poll_message = [&](int timeout_ms) -> bool {
                RawFrame frame;
                std::string rerr;
                auto rs = transport_->read_message(frame, timeout_ms, rerr);
                if (rs == ipc::ReadStatus::Message) {
                    handle_message(frame);
                    handled_input = true;
                    return true;
                }
                if (rs == ipc::ReadStatus::Closed) {
                    log_.log("INFO", "client disconnected");
                    connection_lost = true;
                    connected_ = false;
                } else if (rs == ipc::ReadStatus::Error) {
                    log_.log("ERROR", "IPC read error: " + rerr);
                    connection_lost = true;
                    connected_ = false;
                }
                return false;
            };
            while (poll_message(0)) {
                if (!connected_ || quit_) break;
            }
            // The plugin's background sync thread sends the next grab target as
            // soon as it receives the ACK from the message just handled. Give it
            // a tiny grace window (only when input arrived, so idle steps pay
            // nothing) so the freshest drag target is applied to THIS step.
            if (!connection_lost && connected_ && !quit_ && handled_input && state_ == "RUNNING") {
                while (poll_message(1)) {
                    if (!connected_ || quit_) break;
                }
            }
            if (connection_lost || quit_ || !connected_) break;
            if (state_ == "BAKING") {
                bake_tick();
                continue;
            }
            if (state_ == "RUNNING") {
                if (realtime_priority_ && config_.dt > 0.0) {
                    // Pace steps to the configured frame interval while keeping
                    // the transport responsive during the wait: a drag can send
                    // several GRAB updates per display frame, and each must be
                    // ACKed and applied to the very next step instead of the
                    // engine spinning unthrottled and starving Blender's UI.
                    const double dt = config_.dt;
                    const auto now = Clock::now();
                    if (!pacing_valid_) {
                        next_frame_due_ = now;
                        pacing_valid_ = true;
                    }
                    if (now < next_frame_due_) {
                        const double remain_ms =
                            std::chrono::duration<double, std::milli>(next_frame_due_ - now).count();
                        const int wait_ms = std::clamp(static_cast<int>(std::ceil(remain_ms)), 1, 8);
                        poll_message(wait_ms);
                        if (!connected_ || quit_) break;
                        continue;
                    }
                    adapt_quality_for_next_step();
                    step_running_frame();
                    if (!connected_) break;
                    const auto after = Clock::now();
                    next_frame_due_ += std::chrono::duration_cast<Clock::duration>(
                        std::chrono::duration<double>(dt));
                    if (next_frame_due_ < after) next_frame_due_ = after;
                    continue;
                }
                adapt_quality_for_next_step();
                step_running_frame();
                if (!connected_) break;
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
                continue;
            }
            RawFrame frame;
            std::string rerr;
            auto rs = transport_->read_message(frame, 100, rerr);
            if (rs == ipc::ReadStatus::Timeout) continue;
            if (rs == ipc::ReadStatus::Closed) {
                log_.log("INFO", "client disconnected");
                break;
            }
            if (rs == ipc::ReadStatus::Error) {
                log_.log("ERROR", "IPC read error: " + rerr);
                break;
            }
            handle_message(frame);
        }
        if (cache_writer_) cache_writer_->abort();
        if (transport_) transport_->close();
        log_.log("INFO", "engine exiting");
        return 0;
    }

private:
    Header make_header(uint16_t msg_type, uint16_t flags, uint32_t request_id) {
        Header h;
        h.protocol_major = kProtocolMajor;
        h.protocol_minor = kProtocolMinor;
        h.msg_type = msg_type;
        h.flags = flags;
        h.request_id = request_id;
        h.sequence = send_seq_++;
        return h;
    }

    bool send_json(const std::string& type_name, uint16_t flags, uint32_t request_id,
                   const std::string& job_id, const Value& payload,
                   const std::vector<uint8_t>& binary = {}) {
        if (!transport_ || !connected_) return false;
        uint16_t code = 0;
        if (!msg_type_from_name(type_name, code)) {
            log_.log("ERROR", "internal: cannot map message type " + type_name);
            return false;
        }
        Value env = Value::make_object();
        env["type"] = type_name;
        env["protocol_version"] = kProtocolVersionString;
        env["request_id"] = request_id;
        env["job_id"] = job_id;
        env["payload"] = payload;
        std::string err;
        if (!ipc::send_frame(*transport_, make_header(code, flags, request_id), env.dump(), binary, err)) {
            log_.log("ERROR", "send failed type=" + type_name + ": " + err);
            connected_ = false;
            return false;
        }
        return true;
    }

    bool send_response(const std::string& type_name, uint32_t request_id, const Value& payload,
                       const std::vector<uint8_t>& binary = {}) {
        return send_json(type_name, kFlagResponse, request_id, job_id_, payload, binary);
    }

    bool send_error(uint32_t request_id, const std::string& code, const std::string& message,
                    const std::string& suggestion = "", const std::string& module = "engine",
                    bool response = true) {
        Value p = Value::make_object();
        p["code"] = code;
        p["severity"] = "error";
        p["module"] = module;
        p["message"] = message;
        p["suggestion"] = suggestion;
        uint16_t flags = kFlagError | (response ? kFlagResponse : 0);
        return send_json("ERROR", flags, request_id, job_id_, p);
    }

    bool send_warning(const std::string& code, const std::string& message,
                      const std::string& suggestion = "", const std::string& module = "engine") {
        Value p = Value::make_object();
        p["code"] = code;
        p["severity"] = "warning";
        p["module"] = module;
        p["message"] = message;
        p["suggestion"] = suggestion;
        return send_json("WARNING", 0, 0, job_id_, p);
    }

    bool send_ack(uint32_t request_id, const std::string& command, bool accepted, bool duplicate = false,
                  const std::string& error_code = "", const std::string& message = "") {
        Value p = Value::make_object();
        p["accepted"] = accepted;
        p["command"] = command;
        p["duplicate"] = duplicate;
        p["state"] = state_;
        p["job_id"] = job_id_;
        p["frame_index"] = solver_ready_ ? solver_.frame_index() : 0;
        if (!error_code.empty()) p["error_code"] = error_code;
        if (!message.empty()) p["message"] = message;
        return send_json("COMMAND_ACK", kFlagResponse, request_id, job_id_, p);
    }

    Value engine_memory_value(bool force_sample = false) {
        const auto now = Clock::now();
        if (force_sample || !memory_sampled_ ||
            now - memory_sampled_at_ >= std::chrono::milliseconds(500)) {
            memory_sample_ = sample_process_memory();
            memory_sampled_at_ = now;
            memory_sampled_ = true;
        }
        return memory_info_to_json(memory_sample_);
    }

    void send_state(const std::string& reason) {
        Value p = Value::make_object();
        p["state"] = state_;
        p["job_id"] = job_id_;
        p["frame_index"] = solver_ready_ ? solver_.frame_index() : 0;
        p["reason"] = reason;
        p["engine_memory"] = engine_memory_value();
        send_json("STATE", 0, 0, job_id_, p);
    }

    void send_progress(const std::string& phase, uint32_t current, uint32_t total, int32_t frame_index) {
        Value p = Value::make_object();
        p["phase"] = phase;
        p["current"] = current;
        p["total"] = total;
        p["frame_index"] = frame_index;
        send_json("PROGRESS", 0, 0, job_id_, p);
    }

    void choose_backend() {
        active_backend_ = "cpu";
        backend_warning_.clear();
        // Test-only hook used by the M1 runtime fallback regression. Never set
        // by the Blender add-on; production behavior is unchanged when unset.
        if (test_gpu_sim_enabled()) {
            if (opts_.backend == "opencl" || opts_.backend == "auto") active_backend_ = "opencl";
            return;
        }
        auto probe = gpu::probe_gpu();
        bool has_opencl = false;
        bool has_cuda = false;
        for (const auto& d : probe.devices) {
            if (d.backend == "opencl") has_opencl = true;
            if (d.backend == "cuda") has_cuda = true;
        }
        if (opts_.backend == "cpu") {
            active_backend_ = "cpu";
        } else if (opts_.backend == "opencl") {
            if (has_opencl) {
                active_backend_ = "opencl";
            } else {
                backend_warning_ = "OPENCL_UNAVAILABLE: " + probe.error + "；已回退 CPU";
            }
        } else if (opts_.backend == "cuda") {
            // CUDA is probe/selftest only in this build; never claim GPU solving.
            active_backend_ = "cpu";
            backend_warning_ = has_cuda ? "CUDA_PROBE_ONLY: CUDA 设备仅探测，求解回退 CPU/OpenCL"
                                        : "CUDA_UNAVAILABLE: " + probe.error + "；已回退 CPU";
        } else if (opts_.backend == "auto") {
            active_backend_ = has_opencl ? "opencl" : "cpu";
        }
    }

    void send_capabilities(uint32_t request_id) {
        const bool test_sim = test_gpu_sim_enabled();
        auto probe = test_sim ? gpu::GpuProbeResult{} : gpu::probe_gpu();
        const bool probe_opencl = test_sim || std::any_of(probe.devices.begin(), probe.devices.end(),
            [](const gpu::GpuDevice& d) { return d.backend == "opencl"; });
        Value p = Value::make_object();
        p["engine_version"] = kEngineVersion;
        Value build = Value::make_object();
        build["git"] = build_git_string();
        build["cuda_enabled"] = cuda_compiled();
        build["cuda_toolkit"] = probe.available && !probe.devices.empty() ? probe.devices[0].cuda_runtime : "none";
        build["platform"] = platform_string();
        p["build"] = build;
        p["platform"] = platform_string();
        p["active_backend"] = active_backend_;
        Value backends = Value::make_array();
        backends.array.emplace_back("cpu");
        bool has_opencl = probe_opencl;
        bool has_cuda = false;
        if (!test_sim) {
            for (const auto& d : probe.devices) {
                if (d.backend == "opencl") has_opencl = true;
                if (d.backend == "cuda") has_cuda = true;
            }
        }
        if (has_opencl) backends.array.emplace_back("opencl");
        if (has_cuda) backends.array.emplace_back("cuda");
        p["backends"] = backends;
        Value devices = Value::make_array();
        for (const auto& d : probe.devices) {
            Value dj = Value::make_object();
            dj["index"] = d.index;
            dj["name"] = d.name;
            dj["backend"] = d.backend;
            dj["compute_capability"] = d.compute_capability;
            dj["vram_total_mb"] = static_cast<uint64_t>(d.vram_total_mb);
            dj["vram_free_mb"] = static_cast<uint64_t>(d.vram_free_mb);
            dj["driver_version"] = d.driver_version;
            dj["cuda_runtime"] = d.cuda_runtime;
            devices.array.push_back(dj);
        }
        p["devices"] = devices;
        Value features = Value::make_array();
        for (const char* f : {"xpbd.distance", "xpbd.bending", "pins", "collision.sphere",
                              "collision.plane", "collision.mesh", "collision.self", "interaction.grab",
                              "cache.cspc.v1"}) {
            features.array.emplace_back(f);
        }
        if (has_opencl) {
            features.array.emplace_back("opencl.solver");
            features.array.emplace_back("opencl.self_test");
        }
        if (cuda_compiled()) {
            features.array.emplace_back("cuda.probe");
            features.array.emplace_back("cuda.selftest");
        }
        p["features"] = features;
        p["engine_memory"] = engine_memory_value(true);
        Value warnings = Value::make_array();
        if (!probe.available && !test_sim) {
            warnings.array.emplace_back(probe.error.empty() ? "GPU_UNAVAILABLE" : probe.error);
        }
        if (!backend_warning_.empty()) warnings.array.emplace_back(backend_warning_);
        if (!warnings.array.empty()) p["warnings"] = warnings;
        send_response("CAPABILITIES", request_id, p);
    }

    bool is_duplicate_command(const Value& payload, uint32_t request_id, const std::string& command) {
        if (!payload.is_object() || !payload.contains("command_seq")) return false;
        const Value& sv = payload.at("command_seq");
        if (!sv.is_number() || sv.number < 0) return false;
        uint32_t seq = sv.as_u32();
        std::string job = payload.at("job_id").is_string() ? payload.at("job_id").as_string() : job_id_;
        if (job != seq_job_) {
            seq_job_ = job;
            last_command_seq_ = 0;
        }
        if (seq <= last_command_seq_) {
            log_.log("INFO", "duplicate command ignored command=" + command + " seq=" + std::to_string(seq));
            send_ack(request_id, command, true, true);
            return true;
        }
        last_command_seq_ = seq;
        return false;
    }

    void handle_message(const RawFrame& frame) {
        std::string err;
        auto env_opt = Value::parse(std::string(frame.json_bytes.begin(), frame.json_bytes.end()), &err);
        if (!env_opt) {
            send_error(frame.header.request_id, "E_INVALID_MESSAGE", "invalid JSON header: " + err,
                       "check protocol encoder");
            return;
        }
        const Value& env = *env_opt;
        if (!env.is_object() || !env.at("type").is_string()) {
            send_error(frame.header.request_id, "E_INVALID_MESSAGE", "JSON envelope missing type",
                       "check protocol encoder");
            return;
        }
        const std::string type = env.at("type").as_string();
        uint16_t expected_code = 0;
        if (!msg_type_from_name(type, expected_code) || expected_code != frame.header.msg_type) {
            send_error(frame.header.request_id, "E_INVALID_MESSAGE",
                       "message type mismatch between frame header and JSON: " + type,
                       "check protocol encoder");
            return;
        }
        const uint32_t req = frame.header.request_id;
        const Value& payload = env.at("payload");
        log_.log("INFO", "recv " + type + " req=" + std::to_string(req) + " state=" + state_);
        if (type == "HELLO") {
            send_capabilities(req);
            return;
        }
        if (type == "CREATE_SCENE") {
            handle_create_scene(req, payload, frame.binary);
            return;
        }
        if (type == "UPDATE_COLLIDERS") {
            handle_update_colliders(req, payload, frame.binary);
            return;
        }
        if (type == "UPDATE_COLLIDER_TRANSFORMS") {
            handle_update_collider_transforms(req, payload);
            return;
        }
        if (type == "UPDATE_COLLIDER_DEFORM") {
            handle_update_collider_deform(req, payload, frame.binary);
            return;
        }
        if (type == "UPDATE_PIN_TARGETS") {
            handle_update_pin_targets(req, payload, frame.binary);
            return;
        }
        if (type == "SET_SIMULATION") {
            handle_set_simulation(req, payload);
            return;
        }
        if (type == "START") {
            handle_start(req, payload);
            return;
        }
        if (type == "PAUSE" || type == "RESUME" || type == "STEP" || type == "STOP" || type == "RESET" ||
            type == "GRAB") {
            handle_control(req, type, payload);
            return;
        }
        if (type == "BAKE") {
            handle_bake(req, payload);
            return;
        }
        if (type == "BAKE_CANCEL") {
            if (state_ != "BAKING" || !cache_writer_) {
                send_error(req, "E_INVALID_STATE", "no bake in progress", "start a bake first");
                return;
            }
            cache_writer_->abort();
            cache_writer_.reset();
            state_ = "READY";
            const uint32_t pending_bake = bake_request_id_;
            bake_request_id_ = 0;
            send_ack(req, "BAKE_CANCEL", true);
            send_state("bake_cancelled");
            if (pending_bake != 0) {
                send_error(pending_bake, "E_BAKE_CANCELLED", "bake cancelled by user",
                           "start a new bake when ready", "cache", true);
            }
            return;
        }
        if (type == "INVERSE_FIT") {
            handle_inverse_fit(req, payload, frame.binary);
            return;
        }
        if (type == "SHUTDOWN") {
            if (cache_writer_) {
                cache_writer_->abort();
                cache_writer_.reset();
            }
            solver_.clear_grab();
            state_ = "STOPPED";
            send_ack(req, "SHUTDOWN", true);
            send_state("shutdown");
            quit_ = true;
            return;
        }
        send_error(req, "E_INVALID_MESSAGE", "unknown message type: " + type, "upgrade plugin/engine");
    }

    void handle_update_collider_deform(uint32_t req, const Value& payload, const std::vector<uint8_t>& binary) {
        if (!has_scene_ || !solver_ready_) {
            send_error(req, "E_INVALID_STATE", "scene is not initialized", "create scene and set simulation first");
            return;
        }
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot update colliders during bake", "cancel bake first");
            return;
        }
        const Value& meshes = payload.contains("colliders") ? payload.at("colliders") : Value::make_array();
        if (!meshes.is_array()) {
            send_error(req, "E_INVALID_CONFIG", "colliders must be an array", "send [{id, vertex_count}]");
            return;
        }
        uint32_t pin_count = 0;
        if (payload.contains("pin_count")) {
            const Value& pc = payload.at("pin_count");
            if (!pc.is_number() || pc.number < 0 || pc.number > 10000000 ||
                std::floor(pc.number) != pc.number) {
                send_error(req, "E_INVALID_CONFIG", "pin_count must be a non-negative integer", "check pin_count");
                return;
            }
            pin_count = static_cast<uint32_t>(pc.number);
        }
        if (pin_count > 0 && solver_.pinned_vertex_count() != pin_count) {
            send_error(req, "E_INVALID_CONFIG", "pin_count does not match the scene pin count",
                       "send pin targets only when pins exist");
            return;
        }
        struct Parsed {
            std::string id;
            uint32_t vn = 0;
            std::vector<float> positions;
        };
        std::vector<Parsed> parsed;
        size_t offset = 0;
        for (const auto& mv : meshes.array) {
            if (!mv.is_object() || !mv.contains("id") || !mv.at("id").is_string() ||
                !mv.contains("vertex_count")) {
                send_error(req, "E_INVALID_MESH", "collider update entry needs id and vertex_count",
                           "check colliders payload");
                return;
            }
            const std::string id = mv.at("id").as_string();
            const Value& vnv = mv.at("vertex_count");
            if (!vnv.is_number() || vnv.number <= 0 || vnv.number > 1000000 ||
                std::floor(vnv.number) != vnv.number) {
                send_error(req, "E_INVALID_MESH", "invalid collider vertex_count", "check vertex_count");
                return;
            }
            Parsed pc;
            pc.id = id;
            pc.vn = static_cast<uint32_t>(vnv.number);
            bool exists = false;
            size_t have_vn = 0;
            for (const auto& obj : scene_.collisions) {
                if (obj.type == CollisionObject::Type::Mesh && obj.id == id) {
                    exists = true;
                    have_vn = obj.mesh_positions.size() / 3;
                    break;
                }
            }
            if (!exists) {
                send_error(req, "E_INVALID_MESH", "mesh collider not found: " + id,
                           "send an id that exists in the created scene");
                return;
            }
            if (have_vn != pc.vn) {
                send_error(req, "E_INVALID_MESH", "mesh collider vertex count changed: use UPDATE_COLLIDERS",
                           "rebuild topology with UPDATE_COLLIDERS when vertex count changes");
                return;
            }
            const uint64_t need = static_cast<uint64_t>(pc.vn) * 12ull;
            if (offset + need > binary.size()) {
                send_error(req, "E_INVALID_MESH", "binary length mismatch: collider positions truncated",
                           "append float32 positions for every updated collider");
                return;
            }
            pc.positions.resize(static_cast<size_t>(pc.vn) * 3);
            std::memcpy(pc.positions.data(), binary.data() + offset, need);
            offset += need;
            for (float v : pc.positions) {
                if (!std::isfinite(v)) {
                    send_error(req, "E_INVALID_MESH", "mesh collider contains NaN/Inf vertex",
                               "check collision mesh coordinates");
                    return;
                }
            }
            parsed.push_back(std::move(pc));
        }
        const uint64_t pin_bytes = static_cast<uint64_t>(pin_count) * 12ull;
        if (offset + pin_bytes != binary.size()) {
            send_error(req, "E_INVALID_MESH", "binary length mismatch in UPDATE_COLLIDER_DEFORM",
                       "send exactly the declared collider and pin buffers");
            return;
        }
        std::vector<float> pin_targets;
        if (pin_count > 0) {
            pin_targets.resize(static_cast<size_t>(pin_count) * 3);
            std::memcpy(pin_targets.data(), binary.data() + offset, pin_bytes);
            for (float v : pin_targets) {
                if (!std::isfinite(v)) {
                    send_error(req, "E_INVALID_CONFIG", "pin targets contain NaN/Inf", "check pin targets");
                    return;
                }
            }
        }
        // Validate everything first, then apply; a later error must not leave a
        // half-updated collider/pin set.
        for (const auto& pc : parsed) {
            std::string serr;
            if (!solver_.update_mesh_collider_positions(pc.id, pc.positions, serr)) {
                send_error(req, "E_INVALID_MESH", serr, "check collider geometry");
                return;
            }
        }
        if (pin_count > 0) {
            std::string serr;
            if (!solver_.update_pin_targets(pin_targets, serr)) {
                send_error(req, "E_INVALID_CONFIG", serr, "check pin targets");
                return;
            }
        }
        for (const auto& pc : parsed) {
            for (auto& obj : scene_.collisions) {
                if (obj.type == CollisionObject::Type::Mesh && obj.id == pc.id) {
                    obj.mesh_positions = pc.positions;
                    break;
                }
            }
        }
        Value p = Value::make_object();
        p["updated"] = static_cast<int64_t>(parsed.size());
        p["pin_count"] = static_cast<int64_t>(pin_count);
        p["status"] = "ok";
        send_response("COLLIDER_DEFORM_UPDATED", req, p);
    }

    void handle_update_pin_targets(uint32_t req, const Value& payload, const std::vector<uint8_t>& binary) {
        if (!has_scene_ || !solver_ready_) {
            send_error(req, "E_INVALID_STATE", "scene is not initialized", "create scene and set simulation first");
            return;
        }
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot update pins during bake", "cancel bake first");
            return;
        }
        const Value& pcv = payload.contains("pin_count") ? payload.at("pin_count") : Value{};
        if (!pcv.is_number() || pcv.number <= 0 || pcv.number > 10000000 || std::floor(pcv.number) != pcv.number) {
            send_error(req, "E_INVALID_CONFIG", "pin_count must be a positive integer", "check pin_count");
            return;
        }
        const uint32_t pin_count = static_cast<uint32_t>(pcv.number);
        if (solver_.pinned_vertex_count() != pin_count) {
            send_error(req, "E_INVALID_CONFIG", "pin_count does not match the scene pin count",
                       "send pin targets only when pins exist");
            return;
        }
        const uint64_t pin_bytes = static_cast<uint64_t>(pin_count) * 12ull;
        if (binary.size() != pin_bytes) {
            send_error(req, "E_INVALID_CONFIG", "binary length mismatch in UPDATE_PIN_TARGETS",
                       "append float32[3*P] pin targets");
            return;
        }
        std::vector<float> pin_targets(pin_count * 3);
        std::memcpy(pin_targets.data(), binary.data(), pin_bytes);
        for (float v : pin_targets) {
            if (!std::isfinite(v)) {
                send_error(req, "E_INVALID_CONFIG", "pin targets contain NaN/Inf", "check pin targets");
                return;
            }
        }
        std::string serr;
        if (!solver_.update_pin_targets(pin_targets, serr)) {
            send_error(req, "E_INVALID_CONFIG", serr, "check pin targets");
            return;
        }
        Value p = Value::make_object();
        p["pin_count"] = static_cast<int64_t>(pin_count);
        p["status"] = "ok";
        send_response("PIN_TARGETS_UPDATED", req, p);
    }

    void handle_update_collider_transforms(uint32_t req, const Value& payload) {
        if (!has_scene_ || !solver_ready_) {
            send_error(req, "E_INVALID_STATE", "scene is not initialized", "create scene and set simulation first");
            return;
        }
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot update colliders during bake", "cancel bake first");
            return;
        }
        if (!payload.contains("colliders") || !payload.at("colliders").is_array()) {
            send_error(req, "E_INVALID_CONFIG", "colliders must be an array", "send [{id, matrix[16]}]");
            return;
        }
        struct Pend { std::string id; double m[16]; };
        std::vector<Pend> pend;
        for (const auto& cv : payload.at("colliders").array) {
            if (!cv.is_object() || !cv.contains("id") || !cv.at("id").is_string() ||
                !cv.contains("matrix") || !cv.at("matrix").is_array() ||
                cv.at("matrix").array.size() != 16) {
                send_error(req, "E_INVALID_CONFIG", "collider transform entry needs id and matrix[16]",
                           "check colliders payload");
                return;
            }
            Pend pd;
            pd.id = cv.at("id").as_string();
            for (int k = 0; k < 16; ++k) {
                const Value& nv = cv.at("matrix").array[static_cast<size_t>(k)];
                if (!nv.is_number() || !std::isfinite(nv.number)) {
                    send_error(req, "E_INVALID_CONFIG", "collider transform matrix contains invalid number",
                               "send finite matrix values");
                    return;
                }
                pd.m[k] = nv.number;
            }
            pend.push_back(std::move(pd));
        }
        for (const auto& pd : pend) {
            std::string serr;
            if (!solver_.update_mesh_collider_transform(pd.id, pd.m, serr)) {
                send_error(req, "E_INVALID_MESH", serr, "check collider id/matrix");
                return;
            }
        }
        Value p = Value::make_object();
        p["updated"] = static_cast<int64_t>(pend.size());
        p["status"] = "ok";
        send_response("COLLIDER_TRANSFORMS_UPDATED", req, p);
    }

    void handle_update_colliders(uint32_t req, const Value& payload, const std::vector<uint8_t>& binary) {
        if (!has_scene_) {
            send_error(req, "E_INVALID_STATE", "no scene has been created", "send CREATE_SCENE first");
            return;
        }
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot update colliders during bake", "cancel bake first");
            return;
        }
        const Value& meshes = payload.contains("mesh_colliders") ? payload.at("mesh_colliders") : Value::make_array();
        if (!meshes.is_array() || meshes.array.empty()) {
            send_error(req, "E_INVALID_MESH", "mesh_colliders must be a non-empty array", "send changed mesh colliders");
            return;
        }
        struct ParsedCollider {
            std::string id;
            CollisionObject obj;
        };
        std::vector<ParsedCollider> parsed;
        std::string err;
        size_t offset = 0;
        uint64_t total_tris = 0;
        for (const auto& mv : meshes.array) {
            if (!mv.is_object() || !mv.contains("id") || !mv.at("id").is_string()) {
                send_error(req, "E_INVALID_MESH", "mesh collider update entry missing id", "check mesh_colliders");
                return;
            }
            const std::string id = mv.at("id").as_string();
            double vn_d = 0, tn_d = 0;
            if (!get_number(mv, "vertex_count", 1, 1000000, vn_d, true, err) ||
                !get_number(mv, "triangle_count", 1, 2000000, tn_d, true, err)) {
                send_error(req, "E_INVALID_MESH", "invalid mesh collider update counts: " + err,
                           "check vertex_count/triangle_count");
                return;
            }
            const uint32_t VN = static_cast<uint32_t>(vn_d);
            const uint32_t TN = static_cast<uint32_t>(tn_d);
            total_tris += TN;
            if (total_tris > 2000000ull) {
                send_error(req, "E_INVALID_MESH", "mesh collider triangle budget exceeded (2,000,000)",
                           "simplify collision meshes or split the scene");
                return;
            }
            const uint64_t need = static_cast<uint64_t>(VN) * 12ull + static_cast<uint64_t>(TN) * 12ull;
            if (offset + need > binary.size()) {
                send_error(req, "E_INVALID_MESH", "binary length mismatch: mesh collider update truncated",
                           "append positions and indices for every updated collider");
                return;
            }
            ParsedCollider pc;
            pc.id = id;
            pc.obj.type = CollisionObject::Type::Mesh;
            pc.obj.id = id;
            pc.obj.mesh_positions.resize(static_cast<size_t>(VN) * 3);
            pc.obj.mesh_triangles.resize(static_cast<size_t>(TN) * 3);
            std::memcpy(pc.obj.mesh_positions.data(), binary.data() + offset, static_cast<size_t>(VN) * 12);
            offset += static_cast<size_t>(VN) * 12;
            std::memcpy(pc.obj.mesh_triangles.data(), binary.data() + offset, static_cast<size_t>(TN) * 12);
            offset += static_cast<size_t>(TN) * 12;
            for (uint32_t i = 0; i < VN; ++i) {
                const float* p = &pc.obj.mesh_positions[static_cast<size_t>(i) * 3];
                if (!std::isfinite(p[0]) || !std::isfinite(p[1]) || !std::isfinite(p[2])) {
                    send_error(req, "E_INVALID_MESH", "mesh collider contains NaN/Inf vertex",
                               "check collision mesh coordinates");
                    return;
                }
            }
            for (uint32_t t = 0; t < TN; ++t) {
                const uint32_t a = pc.obj.mesh_triangles[static_cast<size_t>(t) * 3 + 0];
                const uint32_t b = pc.obj.mesh_triangles[static_cast<size_t>(t) * 3 + 1];
                const uint32_t c = pc.obj.mesh_triangles[static_cast<size_t>(t) * 3 + 2];
                if (a >= VN || b >= VN || c >= VN || a == b || b == c || c == a) {
                    send_error(req, "E_INVALID_MESH_INDEX", "invalid updated mesh collider triangle",
                               "check collision mesh triangulation");
                    return;
                }
            }
            parsed.push_back(std::move(pc));
        }
        if (offset != binary.size()) {
            send_error(req, "E_INVALID_MESH", "binary length mismatch in UPDATE_COLLIDERS",
                       "send exactly the declared collider buffers");
            return;
        }
        // All entries validated; apply to solver first (if initialized), then to the scene copy.
        for (const auto& pc : parsed) {
            bool exists = false;
            for (const auto& obj : scene_.collisions) {
                if (obj.type == CollisionObject::Type::Mesh && obj.id == pc.id) { exists = true; break; }
            }
            if (!exists) {
                send_error(req, "E_INVALID_MESH", "mesh collider not found: " + pc.id,
                           "send an id that exists in the created scene");
                return;
            }
            if (solver_ready_) {
                std::string serr;
                if (!solver_.update_mesh_collider(pc.id, pc.obj.mesh_positions, pc.obj.mesh_triangles, serr)) {
                    send_error(req, "E_INVALID_MESH", serr, "check collider geometry");
                    return;
                }
            }
            for (auto& obj : scene_.collisions) {
                if (obj.type == CollisionObject::Type::Mesh && obj.id == pc.id) {
                    obj.mesh_positions = pc.obj.mesh_positions;
                    obj.mesh_triangles = pc.obj.mesh_triangles;
                    break;
                }
            }
        }
        Value p = Value::make_object();
        p["updated"] = static_cast<int64_t>(parsed.size());
        p["status"] = "ok";
        log_.log("INFO", "colliders updated: count=" + std::to_string(parsed.size()));
        send_response("COLLIDERS_UPDATED", req, p);
    }

    void handle_create_scene(uint32_t req, const Value& payload, const std::vector<uint8_t>& binary) {
        if (state_ == "RUNNING" || state_ == "PAUSED" || state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot create scene while simulation is active",
                       "stop or reset the current simulation first");
            return;
        }
        if (!payload.is_object()) {
            send_error(req, "E_INVALID_MESH", "payload must be an object", "check CREATE_SCENE payload");
            return;
        }
        std::string err;
        double n_d = 0, m_d = 0;
        if (!get_number(payload, "vertex_count", 1, 5000000, n_d, true, err) || !get_number(payload, "triangle_count", 1, 15000000, m_d, true, err)) {
            send_error(req, "E_INVALID_MESH", err, "check vertex_count/triangle_count");
            return;
        }
        const uint32_t N = static_cast<uint32_t>(n_d);
        const uint32_t M = static_cast<uint32_t>(m_d);
        const uint64_t expected = static_cast<uint64_t>(N) * 12ull + static_cast<uint64_t>(M) * 12ull;
        if (binary.size() < expected) {
            send_error(req, "E_INVALID_MESH",
                       "binary length mismatch: expected at least " + std::to_string(expected) + " bytes, got " +
                           std::to_string(binary.size()),
                       "send float32[3*N] positions followed by uint32[3*M] triangle indices");
            return;
        }
        Scene scene;
        scene.id = payload.at("scene_id").is_string() ? payload.at("scene_id").as_string() : "scene_1";
        scene.unit = payload.at("unit").is_string() ? payload.at("unit").as_string() : "m";
        if (payload.contains("topology_version") && payload.at("topology_version").is_number()) {
            scene.topology_version = payload.at("topology_version").as_u64();
        }
        scene.rest_positions.resize(static_cast<size_t>(N) * 3);
        scene.triangles.resize(static_cast<size_t>(M) * 3);
        std::memcpy(scene.rest_positions.data(), binary.data(), static_cast<size_t>(N) * 12);
        std::memcpy(scene.triangles.data(), binary.data() + static_cast<size_t>(N) * 12,
                    static_cast<size_t>(M) * 12);
        for (uint32_t i = 0; i < N; ++i) {
            const float* p = &scene.rest_positions[static_cast<size_t>(i) * 3];
            if (!std::isfinite(p[0]) || !std::isfinite(p[1]) || !std::isfinite(p[2])) {
                send_error(req, "E_INVALID_MESH", "vertex position contains NaN/Inf",
                           "fix mesh coordinates before sending");
                return;
            }
        }
        for (uint32_t t = 0; t < M; ++t) {
            const uint32_t a = scene.triangles[static_cast<size_t>(t) * 3 + 0];
            const uint32_t b = scene.triangles[static_cast<size_t>(t) * 3 + 1];
            const uint32_t c = scene.triangles[static_cast<size_t>(t) * 3 + 2];
            if (a >= N || b >= N || c >= N) {
                send_error(req, "E_INVALID_MESH_INDEX",
                           "triangle index out of range at triangle " + std::to_string(t),
                           "check triangulation and vertex ordering");
                return;
            }
            if (a == b || b == c || c == a) {
                send_error(req, "E_INVALID_MESH_INDEX",
                           "degenerate triangle (repeated vertex index) at triangle " + std::to_string(t),
                           "remove degenerate faces");
                return;
            }
        }
        // Pins.
        if (payload.contains("pins")) {
            const Value& pins = payload.at("pins");
            if (!pins.is_array()) {
                send_error(req, "E_INVALID_MESH", "pins must be an array", "check pins payload");
                return;
            }
            for (const auto& pv : pins.array) {
                if (!pv.is_object() || !pv.at("indices").is_array()) {
                    send_error(req, "E_INVALID_MESH", "pin entry must have indices[]", "check pins payload");
                    return;
                }
                Pin pin;
                if (pv.contains("target")) {
                    if (!get_vec3_from_value(pv.at("target"), pin.target, err)) {
                        send_error(req, "E_INVALID_MESH", "invalid pin target: " + err, "check pins payload");
                        return;
                    }
                    pin.has_target = true;
                }
                for (const auto& iv : pv.at("indices").array) {
                    if (!iv.is_number() || iv.number < 0 || iv.number >= N || std::floor(iv.number) != iv.number) {
                        send_error(req, "E_INVALID_MESH", "pin index out of range", "check pin indices");
                        return;
                    }
                    pin.indices.push_back(static_cast<uint32_t>(iv.number));
                }
                if (pv.contains("weights")) {
                    const Value& wv = pv.at("weights");
                    if (!wv.is_array() || wv.array.size() != pin.indices.size()) {
                        send_error(req, "E_INVALID_MESH",
                                   "pin weights must be a number array parallel to indices",
                                   "send one weight in [0,1] per pin index or omit weights");
                        return;
                    }
                    for (const auto& w : wv.array) {
                        if (!w.is_number() || !std::isfinite(w.number) || w.number < 0.0 || w.number > 1.0) {
                            send_error(req, "E_INVALID_MESH", "pin weights must be in [0,1]",
                                       "clamp vertex group weights to 0..1");
                            return;
                        }
                        pin.weights.push_back(static_cast<double>(w.number));
                    }
                }
                scene.pins.push_back(pin);
            }
        }
        // Seam constraints: pairs of cloth vertices that should be stitched together
        // (rest length 0). Compliance is optional; default 5e-5 m/N.
        if (payload.contains("seams")) {
            const Value& seams = payload.at("seams");
            if (!seams.is_array()) {
                send_error(req, "E_INVALID_MESH", "seams must be an array", "check seams payload");
                return;
            }
            if (seams.array.size() > 1000000) {
                send_error(req, "E_INVALID_MESH", "too many seam pairs (max 1,000,000)", "reduce seam count");
                return;
            }
            const uint32_t seam_vertex_count = scene.vertex_count();
            for (const auto& sv : seams.array) {
                if (!sv.is_object()) {
                    send_error(req, "E_INVALID_MESH", "seam entry must be an object", "check seams payload");
                    return;
                }
                if (!sv.contains("a") || !sv.contains("b") || !sv.at("a").is_number() ||
                    !sv.at("b").is_number()) {
                    send_error(req, "E_INVALID_MESH", "seam entry needs numeric a and b indices",
                               "check seams payload");
                    return;
                }
                const double ad = sv.at("a").number, bd = sv.at("b").number;
                if (!std::isfinite(ad) || !std::isfinite(bd) || std::floor(ad) != ad || std::floor(bd) != bd) {
                    send_error(req, "E_INVALID_MESH", "seam indices must be integers", "check seams payload");
                    return;
                }
                if (ad < 0 || bd < 0 || ad >= seam_vertex_count || bd >= seam_vertex_count) {
                    send_error(req, "E_INVALID_MESH", "seam index out of range", "check seams payload");
                    return;
                }
                if (ad == bd) {
                    send_error(req, "E_INVALID_MESH", "seam cannot pair a vertex with itself", "check seams payload");
                    return;
                }
                Seam seam;
                seam.a = static_cast<uint32_t>(ad);
                seam.b = static_cast<uint32_t>(bd);
                double compliance = 5e-5;
                if (sv.contains("compliance")) {
                    if (!get_number(sv, "compliance", 0.0, 1.0, compliance, true, err)) {
                        send_error(req, "E_INVALID_CONFIG", "invalid seam compliance: " + err,
                                   "use 0..1 (typical 5e-5)");
                        return;
                    }
                }
                seam.compliance = compliance;
                scene.seams.push_back(seam);
            }
        }
        // Shear constraints: rest-length distance constraints across quad diagonals
        // (not mesh edges). Sent by the Blender add-on for quad faces.
        if (payload.contains("shears")) {
            const Value& shears = payload.at("shears");
            if (!shears.is_array()) {
                send_error(req, "E_INVALID_MESH", "shears must be an array", "check shears payload");
                return;
            }
            if (shears.array.size() > 2000000) {
                send_error(req, "E_INVALID_MESH", "too many shear constraints (max 2,000,000)", "reduce shear count");
                return;
            }
            const uint32_t shear_vertex_count = scene.vertex_count();
            for (const auto& sv : shears.array) {
                if (!sv.is_object() || !sv.contains("a") || !sv.contains("b") ||
                    !sv.at("a").is_number() || !sv.at("b").is_number()) {
                    send_error(req, "E_INVALID_MESH", "shear entry needs numeric a, b and rest",
                               "check shears payload");
                    return;
                }
                const double ad = sv.at("a").number, bd = sv.at("b").number;
                if (!std::isfinite(ad) || !std::isfinite(bd) || std::floor(ad) != ad || std::floor(bd) != bd ||
                    ad < 0 || bd < 0 || ad >= shear_vertex_count || bd >= shear_vertex_count || ad == bd) {
                    send_error(req, "E_INVALID_MESH", "shear index out of range or self-paired",
                               "check shears payload");
                    return;
                }
                double rest = 0.0;
                if (!sv.contains("rest") || !sv.at("rest").is_number() || !std::isfinite(sv.at("rest").number) ||
                    sv.at("rest").number <= 0.0 || sv.at("rest").number > 1e6) {
                    send_error(req, "E_INVALID_MESH", "shear rest must be a positive finite number",
                               "check shears payload");
                    return;
                }
                rest = sv.at("rest").number;
                double compliance = 5e-5;
                if (sv.contains("compliance")) {
                    if (!get_number(sv, "compliance", 0.0, 1.0, compliance, true, err)) {
                        send_error(req, "E_INVALID_CONFIG", "invalid shear compliance: " + err,
                                   "use 0..1 (typical 5e-5)");
                        return;
                    }
                }
                ShearConstraint sh;
                sh.a = static_cast<uint32_t>(ad);
                sh.b = static_cast<uint32_t>(bd);
                sh.rest = rest;
                sh.compliance = compliance;
                scene.shears.push_back(sh);
            }
        }
        // Collision objects.
        if (payload.contains("collision_objects")) {
            const Value& objs = payload.at("collision_objects");
            if (!objs.is_array()) {
                send_error(req, "E_INVALID_MESH", "collision_objects must be an array", "check collision payload");
                return;
            }
            for (const auto& ov : objs.array) {
                if (!ov.is_object() || !ov.at("type").is_string()) {
                    send_error(req, "E_INVALID_CONFIG", "collision object missing type", "check collision_objects");
                    return;
                }
                CollisionObject co;
                co.id = ov.at("id").is_string() ? ov.at("id").as_string() : "";
                const std::string ct = ov.at("type").as_string();
                if (ct == "sphere") {
                    co.type = CollisionObject::Type::Sphere;
                    if (!get_vec3_from_value(ov.at("center"), co.center, err) ||
                        !get_number(ov, "radius", 1e-9, 1e6, co.radius, true, err)) {
                        send_error(req, "E_INVALID_CONFIG", "invalid sphere collision object: " + err,
                                   "check center/radius");
                        return;
                    }
                } else if (ct == "plane") {
                    co.type = CollisionObject::Type::Plane;
                    if (!get_vec3_from_value(ov.at("point"), co.point, err) ||
                        !get_vec3_from_value(ov.at("normal"), co.normal, err)) {
                        send_error(req, "E_INVALID_CONFIG", "invalid plane collision object: " + err,
                                   "check point/normal");
                        return;
                    }
                    double l = length(co.normal);
                    if (l < 1e-9) {
                        send_error(req, "E_INVALID_CONFIG", "plane normal must be non-zero", "normalize plane normal");
                        return;
                    }
                    co.normal = co.normal * (1.0 / l);
                } else {
                    send_error(req, "E_INVALID_CONFIG", "unsupported collision object type: " + ct,
                               "supported types: sphere, plane");
                    return;
                }
                scene.collisions.push_back(co);
            }
        }
        // Static triangle mesh colliders appended to the binary body, in this order:
        //   float32[3 * vertex_count] positions, uint32[3 * triangle_count] indices
        {
            size_t offset = static_cast<size_t>(expected);
            uint64_t total_mesh_tris = 0;
            if (payload.contains("mesh_colliders")) {
                const Value& meshes = payload.at("mesh_colliders");
                if (!meshes.is_array()) {
                    send_error(req, "E_INVALID_MESH", "mesh_colliders must be an array", "check mesh_colliders payload");
                    return;
                }
                for (const auto& mv : meshes.array) {
                    if (!mv.is_object()) {
                        send_error(req, "E_INVALID_MESH", "mesh collider entry must be an object", "check mesh_colliders");
                        return;
                    }
                    double vn_d = 0, tn_d = 0;
                    if (!get_number(mv, "vertex_count", 1, 1000000, vn_d, true, err) ||
                        !get_number(mv, "triangle_count", 1, 2000000, tn_d, true, err)) {
                        send_error(req, "E_INVALID_MESH", "invalid mesh collider counts: " + err,
                                   "check mesh_colliders vertex_count/triangle_count");
                        return;
                    }
                    const uint32_t VN = static_cast<uint32_t>(vn_d);
                    const uint32_t TN = static_cast<uint32_t>(tn_d);
                    total_mesh_tris += TN;
                    if (total_mesh_tris > 2000000ull) {
                        send_error(req, "E_INVALID_MESH", "mesh collider triangle budget exceeded (2,000,000)",
                                   "simplify collision meshes or split the scene");
                        return;
                    }
                    const uint64_t need = static_cast<uint64_t>(VN) * 12ull + static_cast<uint64_t>(TN) * 12ull;
                    if (offset + need > binary.size()) {
                        send_error(req, "E_INVALID_MESH",
                                   "binary length mismatch: mesh collider data truncated at byte " +
                                       std::to_string(offset),
                                   "append mesh collider positions and indices after cloth buffers");
                        return;
                    }
                    CollisionObject co;
                    co.type = CollisionObject::Type::Mesh;
                    co.id = mv.contains("id") && mv.at("id").is_string() ? mv.at("id").as_string() : "mesh_collider";
                    co.mesh_positions.resize(static_cast<size_t>(VN) * 3);
                    co.mesh_triangles.resize(static_cast<size_t>(TN) * 3);
                    std::memcpy(co.mesh_positions.data(), binary.data() + offset, static_cast<size_t>(VN) * 12);
                    offset += static_cast<size_t>(VN) * 12;
                    std::memcpy(co.mesh_triangles.data(), binary.data() + offset, static_cast<size_t>(TN) * 12);
                    offset += static_cast<size_t>(TN) * 12;
                    for (uint32_t i = 0; i < VN; ++i) {
                        const float* p = &co.mesh_positions[static_cast<size_t>(i) * 3];
                        if (!std::isfinite(p[0]) || !std::isfinite(p[1]) || !std::isfinite(p[2])) {
                            send_error(req, "E_INVALID_MESH", "mesh collider contains NaN/Inf vertex",
                                       "check collision mesh coordinates");
                            return;
                        }
                    }
                    for (uint32_t t = 0; t < TN; ++t) {
                        const uint32_t a = co.mesh_triangles[static_cast<size_t>(t) * 3 + 0];
                        const uint32_t b = co.mesh_triangles[static_cast<size_t>(t) * 3 + 1];
                        const uint32_t c = co.mesh_triangles[static_cast<size_t>(t) * 3 + 2];
                        if (a >= VN || b >= VN || c >= VN || a == b || b == c || c == a) {
                            send_error(req, "E_INVALID_MESH_INDEX", "invalid mesh collider triangle at index " +
                                                                       std::to_string(t),
                                       "check collision mesh triangulation");
                            return;
                        }
                    }
                    scene.collisions.push_back(std::move(co));
                }
            }
            if (offset != binary.size()) {
                send_error(req, "E_INVALID_MESH",
                           "binary length mismatch: consumed " + std::to_string(offset) + " bytes, got " +
                               std::to_string(binary.size()),
                           "send cloth buffers followed by declared mesh_colliders buffers");
                return;
            }
        }
        scene_ = std::move(scene);
        has_scene_ = true;
        has_config_ = false;
        solver_ready_ = false;
        state_ = "SCENE_READY";
        job_id_.clear();
        seq_job_.clear();
        last_command_seq_ = 0;
        Value p = Value::make_object();
        p["scene_id"] = scene_.id;
        p["topology_version"] = scene_.topology_version;
        p["vertex_count"] = scene_.vertex_count();
        p["triangle_count"] = scene_.triangle_count();
        p["unit"] = scene_.unit;
        p["seam_count"] = scene_.seams.size();
        p["shear_count"] = scene_.shears.size();
        p["status"] = "ok";
        log_.log("INFO", "scene created: vertices=" + std::to_string(scene_.vertex_count()) +
                             " triangles=" + std::to_string(scene_.triangle_count()) +
                             " pins=" + std::to_string(scene_.pins.size()) +
                             " seams=" + std::to_string(scene_.seams.size()) +
                             " shears=" + std::to_string(scene_.shears.size()) +
                             " collisions=" + std::to_string(scene_.collisions.size()));
        send_response("SCENE_CREATED", req, p);
        send_state("scene_created");
    }

    void handle_set_simulation(uint32_t req, const Value& payload) {
        if (!has_scene_) {
            send_error(req, "E_INVALID_STATE", "no scene has been created", "send CREATE_SCENE first");
            return;
        }
        if (state_ == "RUNNING" || state_ == "PAUSED" || state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "cannot change simulation config while active",
                       "stop or reset first");
            return;
        }
        if (!payload.is_object()) {
            send_error(req, "E_INVALID_CONFIG", "payload must be an object", "check SET_SIMULATION");
            return;
        }
        SimConfig cfg;
        std::string err;
        if (!get_number(payload, "dt", 1e-5, 0.1, cfg.dt, false, err) ||
            !get_int(payload, "substeps", 1, 64, cfg.substeps, false, 4, err) ||
            !get_int(payload, "iterations", 1, 64, cfg.iterations, false, 8, err)) {
            send_error(req, "E_INVALID_CONFIG", err, "check dt/substeps/iterations");
            return;
        }
        if (cfg.dt == 1.0 / 60.0 && payload.contains("dt")) cfg.dt = payload.at("dt").number;
        if (payload.contains("gravity")) {
            if (!get_vec3_from_value(payload.at("gravity"), cfg.gravity, err)) {
                send_error(req, "E_INVALID_CONFIG", "invalid gravity: " + err, "check gravity");
                return;
            }
        }
        if (!get_number(payload, "damping", 0.0, 0.999, cfg.damping, false, err)) {
            send_error(req, "E_INVALID_CONFIG", err, "check damping");
            return;
        }
        if (!get_int(payload, "preview_every", 1, 100000, cfg.preview_every, false, 1, err)) {
            send_error(req, "E_INVALID_CONFIG", err, "check preview_every");
            return;
        }
        if (payload.contains("seed") && payload.at("seed").is_number() && payload.at("seed").number >= 0) {
            cfg.seed = payload.at("seed").as_u64();
        }
        if (payload.contains("materials") && payload.at("materials").is_array() &&
            !payload.at("materials").array.empty()) {
            const Value& mat = payload.at("materials").array[0];
            if (!mat.is_object()) {
                send_error(req, "E_INVALID_CONFIG", "materials[0] must be an object", "check materials");
                return;
            }
            if (!get_number(mat, "density_kg_m2", 1e-6, 1000.0, cfg.material.density, false, err) ||
                !get_number(mat, "stretch_compliance", 0.0, 1e6, cfg.material.stretch_compliance, false, err) ||
                !get_number(mat, "bend_compliance", 0.0, 1e6, cfg.material.bend_compliance, false, err) ||
                !get_number(mat, "shear_compliance", 0.0, 1e6, cfg.material.shear_compliance, false, err) ||
                !get_number(mat, "friction", 0.0, 1.0, cfg.material.friction, false, err) ||
                !get_number(mat, "thickness_m", 0.0, 0.1, cfg.material.thickness, false, err)) {
                send_error(req, "E_INVALID_CONFIG", "invalid material parameter: " + err, "check materials[0]");
                return;
            }
            // Anisotropic stretch prototype (optional): defaults to isotropic stretch_compliance.
            cfg.material.warp_compliance = cfg.material.stretch_compliance;
            cfg.material.weft_compliance = cfg.material.stretch_compliance;
            cfg.material.anisotropic = mat.contains("anisotropic") && mat.at("anisotropic").as_bool(false);
            if (!get_number(mat, "warp_compliance", 0.0, 1e6, cfg.material.warp_compliance, false, err) ||
                !get_number(mat, "weft_compliance", 0.0, 1e6, cfg.material.weft_compliance, false, err)) {
                send_error(req, "E_INVALID_CONFIG", "invalid anisotropic material parameter: " + err,
                           "check materials[0] warp_compliance/weft_compliance");
                return;
            }
            if (mat.contains("warp_dir")) {
                Vec3 wd{};
                if (!get_vec3_from_value(mat.at("warp_dir"), wd, err) || length(wd) < 1e-9) {
                    send_error(req, "E_INVALID_CONFIG", "warp_dir must be a non-zero 3D vector",
                               "check materials[0].warp_dir");
                    return;
                }
                cfg.material.warp_dir = wd * (1.0 / length(wd));
            }
        }
        if (payload.contains("collision") && payload.at("collision").is_object()) {
            const Value& col = payload.at("collision");
            if (!get_number(col, "thickness_m", 0.0, 0.1, cfg.collision.thickness, false, err) ||
                !get_int(col, "iterations", 1, 16, cfg.collision.iterations, false, 1, err)) {
                send_error(req, "E_INVALID_CONFIG", "invalid collision parameter: " + err, "check collision");
                return;
            }
            cfg.collision.self_collision = col.contains("self_collision") && col.at("self_collision").as_bool(false);
            if (col.contains("self_thickness_m")) {
                if (!get_number(col, "self_thickness_m", 0.0, 0.1, cfg.collision.self_thickness, false, err)) {
                    send_error(req, "E_INVALID_CONFIG", "invalid self_collision parameter: " + err,
                               "self_thickness_m must be 0..0.1");
                    return;
                }
            }
            if (cfg.collision.self_collision && cfg.collision.self_thickness <= 0.0) {
                send_error(req, "E_INVALID_CONFIG", "self_collision requires self_thickness_m > 0",
                           "set a positive self collision thickness");
                return;
            }
        }
        if (payload.contains("dt") && payload.at("dt").is_number()) cfg.dt = payload.at("dt").number;
        cfg.realtime_priority = payload.contains("realtime_priority") &&
                                payload.at("realtime_priority").as_bool(false);
        config_ = cfg;
        has_config_ = true;
        realtime_priority_ = cfg.realtime_priority;
        reset_quality_controller();
        solver_ready_ = false;
        state_ = "READY";
        Value p = Value::make_object();
        p["scene_id"] = scene_.id;
        p["dt"] = cfg.dt;
        p["substeps"] = cfg.substeps;
        p["iterations"] = cfg.iterations;
        p["topology_version"] = scene_.topology_version;
        p["accepted"] = true;
        log_.log("INFO", "config applied: dt=" + std::to_string(cfg.dt) + " substeps=" +
                             std::to_string(cfg.substeps) + " iterations=" + std::to_string(cfg.iterations));
        send_response("CONFIG_APPLIED", req, p);
        send_state("config_applied");
    }

    bool ensure_solver(std::string& err) {
        if (!has_scene_ || !has_config_) {
            err = "scene or simulation config is missing";
            return false;
        }
        if (!solver_.init(scene_, config_, err, active_backend_)) return false;
        if (solver_.backend_name() != active_backend_) {
            const std::string failed_backend = active_backend_;
            backend_warning_ = "backend '" + failed_backend + "' unavailable at solver init: " +
                               solver_.backend_note() + "; using cpu";
            log_.log("WARN", backend_warning_);
            active_backend_ = solver_.backend_name();
            send_warning("W_BACKEND_FALLBACK",
                         "求解后端 " + failed_backend + " 初始化失败，已回退 CPU：" + solver_.backend_note(),
                         "模拟可继续使用；请保存诊断日志并检查显卡驱动/OpenCL 环境", "physics");
        } else if (solver_.backend_name() == "opencl") {
            log_.log("INFO", "OpenCL solver active: " + solver_.backend_note());
        }
        solver_ready_ = true;
        reset_quality_controller();
        return true;
    }

    std::string new_job_id(const Value& payload) {
        if (payload.is_object() && payload.at("job_id").is_string() &&
            !payload.at("job_id").as_string().empty()) {
            return payload.at("job_id").as_string();
        }
        ++job_counter_;
        return "job_" + std::to_string(job_counter_);
    }

    void handle_start(uint32_t req, const Value& payload) {
        if (!has_scene_ || !has_config_) {
            send_error(req, "E_INVALID_STATE", "scene or simulation config is not ready",
                       "create a scene and apply simulation config first");
            return;
        }
        if (state_ == "RUNNING") {
            send_ack(req, "START", true, true);
            return;
        }
        if (state_ == "PAUSED") {
            send_error(req, "E_INVALID_STATE", "simulation is paused", "send RESUME instead of START");
            return;
        }
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "bake is in progress", "wait for bake to finish or cancel it");
            return;
        }
        std::string err;
        if (!ensure_solver(err)) {
            send_error(req, "E_INVALID_CONFIG", "solver initialization failed: " + err,
                       "check mesh and simulation parameters");
            return;
        }
        solver_.clear_grab();
        job_id_ = new_job_id(payload);
        seq_job_ = job_id_;
        last_command_seq_ = 0;
        state_ = "RUNNING";
        send_ack(req, "START", true);
        send_state("started");
        log_.log("INFO", "simulation started job=" + job_id_);
    }

    void handle_control(uint32_t req, const std::string& type, const Value& payload) {
        if (is_duplicate_command(payload, req, type)) return;
        if (type == "GRAB") {
            if (!has_scene_ || !has_config_ || !solver_ready_) {
                send_error(req, "E_INVALID_STATE", "scene or simulation is not ready",
                           "create a scene, apply config and start the simulation first");
                return;
            }
            if (state_ != "RUNNING" && state_ != "PAUSED") {
                send_error(req, "E_INVALID_STATE", "GRAB is only valid while RUNNING or PAUSED",
                           "start or resume the simulation first");
                return;
            }
            bool active = payload.contains("active") ? payload.at("active").as_bool(true) : true;
            if (!active) {
                solver_.clear_grab();
                grab_active_ = false;
                // Give the first frames after release full fidelity again; a
                // transient slow frame during the drag must not lock the session
                // into a permanently reduced quality level.
                quality_level_ = 0;
                quality_cost_ms_[0] = -1.0;
                quality_level_slow_[0] = false;
                fast_streak_ = 0;
                slow_streak_ = 0;
                send_ack(req, "GRAB", true);
                return;
            }
            std::string err;
            Vec3 target;
            if (!get_vec3_from_value(payload.at("target"), target, err)) {
                send_error(req, "E_INVALID_CONFIG", "invalid GRAB target: " + err, "target must be [x,y,z]");
                return;
            }
            if (!payload.contains("indices") || !payload.at("indices").is_array() ||
                payload.at("indices").array.empty()) {
                send_error(req, "E_INVALID_CONFIG", "GRAB requires a non-empty indices array",
                           "pick at least one cloth vertex");
                return;
            }
            std::vector<uint32_t> indices;
            std::vector<Vec3> offsets;
            const uint32_t n = scene_.vertex_count();
            for (const auto& iv : payload.at("indices").array) {
                if (!iv.is_number() || iv.number < 0 || iv.number >= n || std::floor(iv.number) != iv.number) {
                    send_error(req, "E_INVALID_CONFIG", "GRAB vertex index out of range", "check indices");
                    return;
                }
                indices.push_back(static_cast<uint32_t>(iv.number));
            }
            if (payload.contains("offsets")) {
                const Value& ov = payload.at("offsets");
                if (!ov.is_array() || ov.array.size() != indices.size() * 3) {
                    send_error(req, "E_INVALID_CONFIG", "GRAB offsets must be float[3 * indices.size()]",
                               "check offsets");
                    return;
                }
                offsets.reserve(indices.size());
                for (size_t k = 0; k < indices.size(); ++k) {
                    Vec3 off;
                    if (!std::isfinite(ov.array[k * 3].number) || !std::isfinite(ov.array[k * 3 + 1].number) ||
                        !std::isfinite(ov.array[k * 3 + 2].number)) {
                        send_error(req, "E_INVALID_CONFIG", "GRAB offsets contain NaN/Inf", "check offsets");
                        return;
                    }
                    off = Vec3{ov.array[k * 3].number, ov.array[k * 3 + 1].number, ov.array[k * 3 + 2].number};
                    offsets.push_back(off);
                }
            }
            if (!grab_active_) {
                grab_active_ = true;
                // Dragging a single point creates tight folds; keep the full
                // configured substeps/iterations while the user is dragging.
                quality_level_ = 0;
                quality_cost_ms_[0] = -1.0;
                quality_level_slow_[0] = false;
                fast_streak_ = 0;
                slow_streak_ = 0;
                solver_.set_quality_level(0);
            }
            solver_.set_grab(indices, offsets, target);
            send_ack(req, "GRAB", true);
            return;
        }
        if (type == "PAUSE") {
            if (state_ == "PAUSED") {
                send_ack(req, "PAUSE", true, true);
                return;
            }
            if (state_ != "RUNNING") {
                send_error(req, "E_INVALID_STATE", "PAUSE is only valid while RUNNING", "check engine state");
                return;
            }
            state_ = "PAUSED";
            send_ack(req, "PAUSE", true);
            send_state("paused");
            return;
        }
        if (type == "RESUME") {
            if (state_ == "RUNNING") {
                send_ack(req, "RESUME", true, true);
                return;
            }
            if (state_ != "PAUSED") {
                send_error(req, "E_INVALID_STATE", "RESUME is only valid while PAUSED", "check engine state");
                return;
            }
            state_ = "RUNNING";
            pacing_valid_ = false;
            send_ack(req, "RESUME", true);
            send_state("resumed");
            return;
        }
        if (type == "STOP") {
            if (state_ != "RUNNING" && state_ != "PAUSED" && state_ != "BAKING") {
                if (state_ == "STOPPED" || state_ == "READY" || state_ == "SCENE_READY" ||
                    state_ == "CONNECTED") {
                    send_ack(req, "STOP", true, true);
                    return;
                }
                send_error(req, "E_INVALID_STATE", "STOP is only valid while RUNNING/PAUSED/BAKING",
                           "check engine state");
                return;
            }
            if (cache_writer_) {
                cache_writer_->abort();
                cache_writer_.reset();
            }
            solver_.clear_grab();
            state_ = "STOPPED";
            send_ack(req, "STOP", true);
            send_state("stopped");
            log_.log("INFO", "simulation stopped job=" + job_id_);
            return;
        }
        if (type == "RESET") {
            if (!has_scene_ || !has_config_) {
                send_error(req, "E_INVALID_STATE", "cannot reset without scene and config",
                           "create scene and apply config first");
                return;
            }
            if (state_ == "RUNNING" || state_ == "PAUSED" || state_ == "BAKING" || state_ == "STOPPED" ||
                state_ == "READY" || state_ == "SCENE_READY") {
                if (cache_writer_) {
                    cache_writer_->abort();
                    cache_writer_.reset();
                }
                std::string err;
                if (!ensure_solver(err)) {
                    send_error(req, "E_INVALID_CONFIG", "solver reset failed: " + err, "check mesh/config");
                    return;
                }
                solver_.clear_grab();
                state_ = "READY";
                job_id_.clear();
                seq_job_.clear();
                last_command_seq_ = 0;
                send_ack(req, "RESET", true);
                send_state("reset");
                return;
            }
            send_error(req, "E_INVALID_STATE", "cannot reset in current state", "check engine state");
            return;
        }
        if (type == "STEP") {
            if (state_ == "RUNNING" || state_ == "BAKING" || state_ == "ERROR") {
                send_error(req, "E_INVALID_STATE", "STEP is only valid while PAUSED/READY/STOPPED",
                           "pause the simulation first");
                return;
            }
            if (!has_scene_ || !has_config_) {
                send_error(req, "E_INVALID_STATE", "scene or simulation config is not ready",
                           "create scene and apply config first");
                return;
            }
            int steps = 1;
            std::string err;
            if (!get_int(payload, "steps", 1, 64, steps, false, 1, err)) {
                send_error(req, "E_INVALID_CONFIG", err, "steps must be 1..64");
                return;
            }
            if (state_ == "READY" || state_ == "STOPPED" || !solver_ready_) {
                if (!ensure_solver(err)) {
                    send_error(req, "E_INVALID_CONFIG", "solver initialization failed: " + err,
                               "check mesh and simulation parameters");
                    return;
                }
                if (job_id_.empty()) job_id_ = new_job_id(payload);
            }
            // Manual step / baking always use the exact configured quality.
            solver_.set_quality_level(0);
            for (int i = 0; i < steps; ++i) {
                if (!solver_.step(err)) {
                    state_ = "PAUSED";
                    send_error(req, "E_SOLVER_UNSTABLE", "solver failed: " + err,
                               "reduce dt/substeps or check mesh quality");
                    send_state("solver_error");
                    return;
                }
                check_runtime_backend_fallback();
                send_frame_result();
            }
            state_ = "PAUSED";
            send_ack(req, "STEP", true);
            send_state("stepped");
            return;
        }
        send_error(req, "E_INVALID_MESSAGE", "unknown control command: " + type, "check protocol");
    }

    void handle_bake(uint32_t req, const Value& payload) {
        if (state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "bake already in progress", "wait or cancel current bake");
            return;
        }
        if (!has_scene_ || !has_config_) {
            send_error(req, "E_INVALID_STATE", "scene or simulation config is not ready",
                       "create scene and apply simulation config first");
            return;
        }
        if (!payload.is_object()) {
            send_error(req, "E_BAKE_RANGE", "payload must be an object", "check BAKE payload");
            return;
        }
        const std::string path = payload.at("cache_path").is_string() ? payload.at("cache_path").as_string() : "";
        if (path.empty()) {
            send_error(req, "E_BAKE_IO", "cache_path is empty", "set a writable .cspc path");
            return;
        }
        std::string err;
        double fs_d = 0, fe_d = 0;
        if (!get_number(payload, "frame_start", -1000000, 10000000, fs_d, true, err) ||
            !get_number(payload, "frame_end", -1000000, 10000000, fe_d, true, err) ||
            std::floor(fs_d) != fs_d || std::floor(fe_d) != fe_d) {
            send_error(req, "E_BAKE_RANGE", "invalid frame_start/frame_end: " + err,
                       "use integer frame numbers with frame_end >= frame_start");
            return;
        }
        int32_t fstart = static_cast<int32_t>(fs_d), fend = static_cast<int32_t>(fe_d);
        if (fend < fstart || static_cast<int64_t>(fend) - fstart > 1000000) {
            send_error(req, "E_BAKE_RANGE", "frame_end must be >= frame_start and range <= 1,000,000 frames",
                       "fix bake range");
            return;
        }
        bool overwrite = payload.at("overwrite").as_bool(false);
        bool do_reset = payload.at("reset").as_bool(false);
        double fps_num_d = 30, fps_den_d = 1;
        if (!get_number(payload, "fps_num", 1, 1000000, fps_num_d, false, err) ||
            !get_number(payload, "fps_den", 1, 1000000, fps_den_d, false, err)) {
            send_error(req, "E_INVALID_CONFIG", "invalid fps_num/fps_den", "check frame rate");
            return;
        }
        std::string init_err;
        if (do_reset || !solver_ready_) {
            if (!ensure_solver(init_err)) {
                send_error(req, "E_INVALID_CONFIG", "solver initialization failed: " + init_err,
                           "check mesh and simulation parameters");
                return;
            }
        }
        if (!solver_ready_) {
            if (!ensure_solver(init_err)) {
                send_error(req, "E_INVALID_CONFIG", "solver initialization failed: " + init_err,
                           "check mesh and simulation parameters");
                return;
            }
        }
        solver_.clear_grab();
        // Baking is offline and must always use the exact configured quality,
        // never the reduced interactive preview level.
        solver_.set_quality_level(0);
        // Advance to frame_start if necessary, or reject rewind without reset.
        while (static_cast<int32_t>(solver_.frame_index()) < fstart) {
            if (!solver_.step(init_err)) {
                send_error(req, "E_SOLVER_UNSTABLE", "solver failed before bake start: " + init_err,
                           "reduce dt/substeps or check mesh quality");
                return;
            }
            check_runtime_backend_fallback();
        }
        if (static_cast<int32_t>(solver_.frame_index()) > fstart) {
            send_error(req, "E_BAKE_RANGE",
                       "current frame " + std::to_string(solver_.frame_index()) +
                           " is beyond bake frame_start " + std::to_string(fstart),
                       "send reset=true or RESET before baking from an earlier frame");
            return;
        }
        if (job_id_.empty()) job_id_ = new_job_id(payload);
        seq_job_ = job_id_;
        cache::CacheHeader h;
        h.engine_version = kEngineVersion;
        h.topology_version = scene_.topology_version;
        h.vertex_count = scene_.vertex_count();
        h.triangle_count = scene_.triangle_count();
        h.frame_start = fstart;
        h.frame_count = static_cast<uint32_t>(fend - fstart + 1);
        h.frame_rate_num = static_cast<uint32_t>(fps_num_d);
        h.frame_rate_den = static_cast<uint32_t>(fps_den_d);
        h.frame_bytes = scene_.vertex_count() * 3u * 4u;
        h.params_sha256 = cache::sha256(config_canonical_json(config_));
        auto writer = std::make_unique<cache::CacheWriter>();
        if (!writer->open(path, h, overwrite, err)) {
            send_error(req, "E_BAKE_IO", "cannot open cache for writing: " + err,
                       "check cache directory permissions and overwrite flag");
            return;
        }
        cache_writer_ = std::move(writer);
        bake_request_id_ = req;
        bake_frame_end_ = fend;
        bake_total_ = h.frame_count;
        bake_written_ = 0;
        bake_path_ = path;
        bake_last_progress_ = 0;
        state_ = "BAKING";
        Value p = Value::make_object();
        p["cache_path"] = path;
        p["frame_start"] = fstart;
        p["frame_end"] = fend;
        state_ = "BAKING";
        log_.log("INFO", "bake started path=" + path + " range=" + std::to_string(fstart) + ".." +
                             std::to_string(fend));
        send_state("bake_started");
        send_progress("bake", 0, bake_total_, fstart);
    }

    void bake_tick() {
        if (!cache_writer_ || state_ != "BAKING") return;
        std::string err;
        if (!cache_writer_->add_frame(static_cast<int32_t>(solver_.frame_index()), solver_.sim_time(),
                                      solver_.positions_f32(), err)) {
            cache_writer_->abort();
            cache_writer_.reset();
            state_ = "STOPPED";
            send_error(bake_request_id_, "E_BAKE_IO", "cache write failed: " + err,
                       "check disk space/permissions", "cache", false);
            send_state("bake_failed");
            return;
        }
        bake_written_ += 1;
        const uint32_t cur = bake_written_;
        const uint32_t total = bake_total_;
        const int32_t current_frame = static_cast<int32_t>(solver_.frame_index());
        if (cur == total || cur - bake_last_progress_ >= std::max<uint32_t>(1, total / 20)) {
            bake_last_progress_ = cur;
            send_progress("bake", cur, total, current_frame);
        }
        if (cur >= total) {
            std::filesystem::path p = bake_path_;
            if (!cache_writer_->finalize(err)) {
                cache_writer_.reset();
                state_ = "STOPPED";
                send_error(bake_request_id_, "E_BAKE_IO", "cache finalize failed: " + err,
                           "check disk space and file locks", "cache", false);
                send_state("bake_failed");
                return;
            }
            uint64_t file_bytes = 0;
            std::error_code ec;
            file_bytes = std::filesystem::file_size(p, ec);
            cache_writer_.reset();
            Value resp = Value::make_object();
            resp["cache_path"] = bake_path_;
            resp["frame_count"] = bake_total_;
            resp["frame_start"] = static_cast<int32_t>(solver_.frame_index()) -
                                  static_cast<int32_t>(bake_total_) + 1;
            resp["frame_end"] = current_frame;
            resp["file_bytes"] = file_bytes;
            resp["cache_version"] = 1;
            resp["engine_version"] = kEngineVersion;
            resp["params_sha256"] = hex_encode(cache::sha256(config_canonical_json(config_)).data(), 32);
            resp["completed"] = true;
            state_ = "READY";
            log_.log("INFO", "bake done path=" + bake_path_ + " frames=" + std::to_string(bake_total_) +
                                 " bytes=" + std::to_string(file_bytes));
            send_json("BAKE_DONE", kFlagResponse, bake_request_id_, job_id_, resp);
            send_state("bake_done");
            return;
        }
        if (!solver_.step(err)) {
            cache_writer_->abort();
            cache_writer_.reset();
            state_ = "STOPPED";
            send_error(bake_request_id_, "E_SOLVER_UNSTABLE", "solver failed during bake: " + err,
                       "reduce dt/substeps or check mesh quality", "physics", false);
            send_state("bake_failed");
            return;
        }
        check_runtime_backend_fallback();
    }

    // Iterative inverse simulation: repeatedly simulate forward from the current
    // rest shape, compare the relaxed result with a target shape, and move the
    // rest shape opposite to the residual. Multiple passes converge on a
    // pre-distorted rest/pattern shape whose simulation lands near the target.
    void handle_inverse_fit(uint32_t req, const Value& payload, const std::vector<uint8_t>& binary) {
        if (!has_scene_ || !has_config_) {
            send_error(req, "E_INVALID_STATE", "scene or simulation config is not ready",
                       "submit scene and simulation parameters first");
            return;
        }
        if (state_ == "RUNNING" || state_ == "PAUSED" || state_ == "BAKING") {
            send_error(req, "E_INVALID_STATE", "stop the simulation before inverse fit",
                       "click Stop first");
            return;
        }
        const uint32_t n = scene_.vertex_count();
        if (binary.size() != static_cast<size_t>(n) * 12ull) {
            send_error(req, "E_INVALID_MESH",
                       "INVERSE_FIT binary must be float32[3*N] target positions (N=" + std::to_string(n) + ")",
                       "send target vertex positions in engine coordinates");
            return;
        }
        std::vector<float> target(static_cast<size_t>(n) * 3);
        std::memcpy(target.data(), binary.data(), target.size() * sizeof(float));
        for (uint32_t i = 0; i < n; ++i) {
            if (!std::isfinite(target[i * 3]) || !std::isfinite(target[i * 3 + 1]) ||
                !std::isfinite(target[i * 3 + 2])) {
                send_error(req, "E_INVALID_MESH", "target positions contain NaN/Inf", "fix target mesh");
                return;
            }
        }
        int iterations = 6, steps = 8;
        double lr = 0.5;
        std::string err;
        if (!get_int(payload, "iterations", 1, 30, iterations, false, 6, err) ||
            !get_int(payload, "steps", 1, 60, steps, false, 8, err) ||
            !get_number(payload, "learning_rate", 0.05, 1.0, lr, false, err)) {
            send_error(req, "E_INVALID_CONFIG", err, "check iterations/steps/learning_rate");
            return;
        }
        // Pinned vertices are anchored to the corresponding target positions
        // during fitting, otherwise pins would hold the cloth at the old rest shape.
        std::vector<Pin> fit_pins;
        for (const auto& pin : scene_.pins) {
            for (uint32_t idx : pin.indices) {
                if (idx >= n) continue;
                Pin fp;
                fp.indices.push_back(idx);
                fp.has_target = true;
                fp.target = Vec3{target[idx * 3], target[idx * 3 + 1], target[idx * 3 + 2]};
                fit_pins.push_back(fp);
            }
        }
        std::vector<uint8_t> is_pin(n, 0);
        for (const auto& pin : scene_.pins) {
            for (uint32_t idx : pin.indices) if (idx < n) is_pin[idx] = 1;
        }
        std::vector<float> current_rest = scene_.rest_positions;
        std::vector<float> best_rest = current_rest;
        std::vector<float> best_sim(static_cast<size_t>(n) * 3, 0.0f);
        std::vector<float> last_good_rest = current_rest;
        std::vector<float> last_good_sim;
        double best_rms = std::numeric_limits<double>::infinity();
        double initial_rms = 0.0;
        double last_good_rms = std::numeric_limits<double>::infinity();
        double cur_lr = lr;
        int best_iter = 0;
        int completed = 0;
        std::string fit_backend = active_backend_;
        bool fit_fallback_warned = false;
        for (int it = 0; it < iterations; ++it) {
            Scene s = scene_;
            s.rest_positions = current_rest;
            s.pins = fit_pins;
            SimConfig cfg = config_;
            cfg.realtime_priority = false;
            Solver tmp;
            std::string ierr;
            if (!tmp.init(s, cfg, ierr, fit_backend)) {
                send_error(req, "E_INVALID_CONFIG", "inverse fit solver init failed: " + ierr,
                           "check scene and simulation parameters", "physics");
                return;
            }
            if (tmp.backend_name() != fit_backend) {
                if (!fit_fallback_warned) {
                    fit_fallback_warned = true;
                    send_warning("W_BACKEND_FALLBACK",
                                 "逆向拟合 GPU 初始化失败，已回退 CPU：" + tmp.backend_note(),
                                 "拟合可继续使用 CPU；请保存诊断日志并检查显卡驱动/OpenCL 环境", "physics");
                }
                fit_backend = tmp.backend_name();
            }
            for (int f = 0; f < steps; ++f) {
                if (!tmp.step(ierr)) {
                    send_error(req, "E_SOLVER_UNSTABLE", "inverse fit simulation failed: " + ierr,
                               "reduce learning_rate/steps or check mesh and parameters", "physics");
                    return;
                }
            }
            if (tmp.backend_name() != fit_backend) {
                if (!fit_fallback_warned) {
                    fit_fallback_warned = true;
                    send_warning("W_BACKEND_FALLBACK",
                                 "逆向拟合 GPU 运行时失败，已回退 CPU：" + tmp.backend_note(),
                                 "拟合已由 CPU 完成当前迭代；请保存诊断日志并检查显卡驱动/OpenCL 环境", "physics");
                }
                fit_backend = tmp.backend_name();
            }
            completed = it + 1;
            const std::vector<float>& sim = tmp.positions_f32();
            double sum = 0.0;
            for (uint32_t i = 0; i < n; ++i) {
                double dx = target[i * 3] - sim[i * 3];
                double dy = target[i * 3 + 1] - sim[i * 3 + 1];
                double dz = target[i * 3 + 2] - sim[i * 3 + 2];
                sum += dx * dx + dy * dy + dz * dz;
            }
            const double rms = std::sqrt(sum / std::max<uint32_t>(1, n));
            if (it == 0) initial_rms = rms;
            if (rms < best_rms) {
                best_rms = rms;
                best_sim = sim;
                best_rest = current_rest;
                best_iter = it + 1;
            }
            if (it == iterations - 1) break;
            const bool worse = (it > 0 && rms > last_good_rms + 1e-9);
            const std::vector<float>& base_rest = worse ? last_good_rest : current_rest;
            const std::vector<float>& base_sim = worse ? last_good_sim : sim;
            if (worse) {
                cur_lr *= 0.5;
                if (cur_lr < 0.02) cur_lr = 0.02;
            } else {
                last_good_rest = current_rest;
                last_good_sim = sim;
                last_good_rms = rms;
            }
            std::vector<float> cand = base_rest;
            constexpr double kMaxStep = 0.25;
            for (uint32_t i = 0; i < n; ++i) {
                if (is_pin[i]) continue;
                double dx = target[i * 3] - base_sim[i * 3];
                double dy = target[i * 3 + 1] - base_sim[i * 3 + 1];
                double dz = target[i * 3 + 2] - base_sim[i * 3 + 2];
                double d = std::sqrt(dx * dx + dy * dy + dz * dz);
                if (!(d > 1e-12)) continue;
                double scale = cur_lr;
                if (d * scale > kMaxStep) scale = kMaxStep / d;
                cand[i * 3] += static_cast<float>(dx * scale);
                cand[i * 3 + 1] += static_cast<float>(dy * scale);
                cand[i * 3 + 2] += static_cast<float>(dz * scale);
            }
            current_rest.swap(cand);
        }
        Value p = Value::make_object();
        p["iterations"] = completed;
        p["steps_per_iteration"] = steps;
        p["learning_rate"] = lr;
        p["best_iteration"] = best_iter;
        p["initial_rms_error"] = initial_rms;
        p["rms_error"] = best_rms;
        p["vertex_count"] = n;
        p["positions_encoding"] = "f32le_xyz";
        p["rest_positions_encoding"] = "f32le_xyz";
        p["binary_layout"] = "best_simulated_positions f32[3N] followed by best_rest_positions f32[3N]";
        p["backend"] = fit_backend;
        std::vector<uint8_t> out(static_cast<size_t>(n) * 3 * 2 * sizeof(float));
        std::memcpy(out.data(), best_sim.data(), static_cast<size_t>(n) * 3 * sizeof(float));
        std::memcpy(out.data() + static_cast<size_t>(n) * 3 * sizeof(float), best_rest.data(),
                    static_cast<size_t>(n) * 3 * sizeof(float));
        log_.log("INFO", "inverse fit done: iterations=" + std::to_string(completed) +
                             " best_iter=" + std::to_string(best_iter) +
                             " rms=" + std::to_string(best_rms));
        send_response("INVERSE_FIT", req, p, out);
    }

    void reset_quality_controller() {
        quality_level_ = 0;
        fast_streak_ = 0;
        slow_streak_ = 0;
        grab_active_ = false;
        pacing_valid_ = false;
        for (int i = 0; i < kMaxQualityLevel + 1; ++i) {
            quality_cost_ms_[i] = -1.0;
            quality_level_slow_[i] = false;
        }
        solver_.set_quality_level(0);
    }

    void adapt_quality_for_next_step() {
        if (!realtime_priority_ || grab_active_) quality_level_ = 0;
        solver_.set_quality_level(quality_level_);
    }

    // Choose the smallest adaptive quality level that keeps the step time close
    // to real time. Target ~26ms upper bound (still ~40 fps and far closer to
    // real-time than a 300ms frame); drop to the cheapest level immediately when
    // a step is >4x over budget. Fast levels are only retried upward when they
    // were not already measured as too slow, avoiding level oscillation.
    void note_step_quality(double step_ms) {
        if (!realtime_priority_) {
            quality_level_ = 0;
            solver_.set_quality_level(0);
            return;
        }
        if (grab_active_) {
            quality_level_ = 0;
            fast_streak_ = 0;
            slow_streak_ = 0;
            solver_.set_quality_level(0);
            return;
        }
        const int level = std::clamp(quality_level_, 0, kMaxQualityLevel);
        double& cost = quality_cost_ms_[level];
        cost = (cost < 0.0) ? step_ms : (cost * 0.6 + step_ms * 0.4);
        constexpr double kTargetHighMs = 26.0;
        constexpr double kTargetLowMs = 11.0;
        if (cost > kTargetHighMs) {
            // A single OS scheduling spike must not permanently demote a level:
            // only downgrade after 3 consecutive over-budget steps, or at once
            // for a grossly slow first step (>4x the budget).
            ++slow_streak_;
            if (step_ms > kTargetHighMs * 4.0) slow_streak_ = 3;
            fast_streak_ = 0;
            if (slow_streak_ >= 3) {
                slow_streak_ = 0;
                quality_level_slow_[level] = true;
                int next = level + 1;
                if (cost > kTargetHighMs * 16.0) next = 4;
                else if (cost > kTargetHighMs * 4.0) next = std::max(level + 1, 3);
                else if (cost > kTargetHighMs * 2.0) next = level + 2;
                quality_level_ = std::min(kMaxQualityLevel, next);
                if (quality_level_ != level) quality_cost_ms_[quality_level_] = -1.0;
            }
        } else if (cost < kTargetLowMs && level > 0) {
            slow_streak_ = 0;
            if (++fast_streak_ >= 8) {
                fast_streak_ = 0;
                if (!quality_level_slow_[level - 1]) {
                    quality_level_ = level - 1;
                    quality_cost_ms_[quality_level_] = -1.0;
                }
            }
        } else {
            slow_streak_ = 0;
            fast_streak_ = 0;
        }
        solver_.set_quality_level(quality_level_);
    }

    // Called after every successful solver_.step(). Solver switches its own
    // backend_name_ to "cpu" on a runtime GPU failure after restoring the
    // step-start state; surface that transition once to the plugin as a
    // non-fatal WARNING and stop treating the session as GPU-backed.
    void check_runtime_backend_fallback() {
        if (active_backend_ == "opencl" && solver_.backend_name() == "cpu") {
            const std::string note = solver_.backend_note();
            backend_warning_ = "BACKEND_FALLBACK: " +
                               (note.empty() ? std::string("OpenCL runtime failure") : note) + "；已回退 CPU";
            log_.log("WARN", backend_warning_);
            active_backend_ = "cpu";
            send_warning("W_BACKEND_FALLBACK",
                         (note.empty() ? std::string("OpenCL 运行时失败") : note) + "；当前步已自动回退 CPU 完成",
                         "模拟可继续使用；请保存诊断日志并检查显卡驱动/OpenCL 环境", "physics");
        }
    }

    void step_running_frame() {
        std::string err;
        if (!solver_.step(err)) {
            state_ = "PAUSED";
            send_error(0, "E_SOLVER_UNSTABLE", "solver failed: " + err,
                       "reduce dt/substeps or check mesh quality", "physics", false);
            send_state("solver_error");
            return;
        }
        check_runtime_backend_fallback();
        note_step_quality(solver_.stats().step_ms);
        if (config_.preview_every <= 1 ||
            (solver_.frame_index() % static_cast<uint32_t>(config_.preview_every)) == 0) {
            send_frame_result();
        }
    }

    void send_frame_result() {
        const auto& pos = solver_.positions_f32();
        Value p = Value::make_object();
        p["frame_index"] = solver_.frame_index();
        p["sim_time"] = solver_.sim_time();
        p["topology_version"] = solver_.topology_version();
        p["vertex_count"] = solver_.vertex_count();
        p["positions_encoding"] = "f32le_xyz";
        p["has_velocities"] = false;
        Value stats = Value::make_object();
        const auto& s = solver_.stats();
        stats["step_ms"] = s.step_ms;
        stats["constraint_ms"] = s.constraint_ms;
        stats["collision_ms"] = s.collision_ms;
        stats["iterations"] = s.iterations;
        stats["substeps"] = s.substeps;
        stats["collision_iterations"] = s.collision_iterations;
        stats["slice_stride"] = s.slice_stride;
        stats["quality_level"] = s.quality_level;
        stats["backend"] = solver_.backend_name();
        stats["gpu_used"] = s.gpu_used;
        stats["realtime_priority"] = realtime_priority_;
        stats["constraint_max_error"] = s.constraint_max_error;
        stats["stretch_max_ratio"] = s.stretch_max_ratio;
        stats["stretch_min_ratio"] = s.stretch_min_ratio;
        stats["stretch_mean_ratio"] = s.stretch_mean_ratio;
        stats["seam_max_error"] = s.seam_max_error;
        stats["seam_mean_error"] = s.seam_mean_error;
        stats["stretch_constraint_count"] = s.stretch_constraint_count;
        stats["shear_constraint_count"] = s.shear_constraint_count;
        stats["seam_constraint_count"] = s.seam_constraint_count;
        stats["collisions"] = s.collisions;
        stats["self_collisions"] = s.self_collisions;
        stats["collision_max_depth"] = s.collision_max_depth;
        stats["self_collision_max_depth"] = s.self_collision_max_depth;
        stats["stable"] = s.stable;
        stats["engine_memory"] = engine_memory_value();
        p["stats"] = stats;
        std::vector<uint8_t> binary(pos.size() * sizeof(float));
        std::memcpy(binary.data(), pos.data(), binary.size());
        send_json("FRAME_RESULT", 0, 0, job_id_, p, binary);
    }

    ServerOptions opts_;
    Logger log_;
    std::unique_ptr<ipc::Transport> transport_;
    uint32_t send_seq_ = 0;
    bool connected_ = true;
    bool quit_ = false;
    bool realtime_priority_ = false;
    bool grab_active_ = false;
    bool pacing_valid_ = false;
    Clock::time_point next_frame_due_{};
    static constexpr int kMaxQualityLevel = 5;
    int quality_level_ = 0;
    double quality_cost_ms_[kMaxQualityLevel + 1] = {-1.0, -1.0, -1.0, -1.0, -1.0, -1.0};
    bool quality_level_slow_[kMaxQualityLevel + 1] = {false, false, false, false, false, false};
    int fast_streak_ = 0;
    int slow_streak_ = 0;
    std::string active_backend_ = "cpu";
    std::string backend_warning_;
    std::string state_ = "CONNECTED";
    ProcessMemoryInfo memory_sample_;
    Clock::time_point memory_sampled_at_{};
    bool memory_sampled_ = false;
    std::string job_id_;
    int job_counter_ = 0;
    Scene scene_;
    bool has_scene_ = false;
    SimConfig config_;
    bool has_config_ = false;
    Solver solver_;
    bool solver_ready_ = false;
    std::string seq_job_;
    uint32_t last_command_seq_ = 0;

    std::unique_ptr<cache::CacheWriter> cache_writer_;
    uint32_t bake_request_id_ = 0;
    int32_t bake_frame_end_ = 0;
    uint32_t bake_total_ = 0;
    uint32_t bake_written_ = 0;
    uint32_t bake_last_progress_ = 0;
    std::string bake_path_;
};

}  // namespace

int run_server(const ServerOptions& options) {
    Server server(options);
    return server.run();
}

}  // namespace csp::server
