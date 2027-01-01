#include <benchmark/benchmark.h>
#include <string>

#include "csp/json.h"

namespace {
const std::string kDoc =
    "{\"type\":\"FRAME_RESULT\",\"payload\":{\"frame\":120,\"stats\":{\"step_ms\":8.4,"
    "\"constraint_max_error\":0.002,\"collisions\":256,\"self_collisions\":12,"
    "\"backend\":\"opencl\",\"gpu_used\":true},\"positions\":[0.1,0.2,0.3,0.4]}}";

static void BM_JsonParseFrameResult(benchmark::State& state) {
  for (auto _ : state) {
    std::string err;
    auto parsed = csp::json::Value::parse(kDoc, &err);
    benchmark::DoNotOptimize(parsed);
  }
}
BENCHMARK(BM_JsonParseFrameResult);

static void BM_JsonDumpFrameResult(benchmark::State& state) {
  std::string err;
  auto parsed = csp::json::Value::parse(kDoc, &err);
  for (auto _ : state) {
    std::string out = parsed->dump(2);
    benchmark::DoNotOptimize(out.size());
  }
}
BENCHMARK(BM_JsonDumpFrameResult);
}  // namespace

BENCHMARK_MAIN();
