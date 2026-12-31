#pragma once

#include <string>

namespace csp::server {

struct ServerOptions {
    std::string channel;
    std::string token;
    std::string log_dir;
    std::string backend = "auto";  // auto | cpu | cuda
    int handshake_timeout_ms = 30000;
};

int run_server(const ServerOptions& options);

}  // namespace csp::server
