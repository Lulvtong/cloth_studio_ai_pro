cmake_minimum_required(VERSION 3.22)
project(cloth_dev_benchmarks LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

include(FetchContent)
set(BENCHMARK_ENABLE_TESTING OFF CACHE BOOL "" FORCE)
set(BENCHMARK_ENABLE_GTEST_TESTS OFF CACHE BOOL "" FORCE)
FetchContent_Declare(
  benchmark
  GIT_REPOSITORY https://github.com/google/benchmark.git
  GIT_TAG v1.10.0
  GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(benchmark)

add_executable(bench_json bench_json.cpp ../../engine/core/src/json.cpp)
target_include_directories(bench_json PRIVATE ../../engine/core/include)
if(MSVC)
  target_compile_options(bench_json PRIVATE /W3 /utf-8)
endif()
target_link_libraries(bench_json PRIVATE benchmark::benchmark)
