cmake_minimum_required(VERSION 3.22)
project(cloth_studio_ai_pro_engine VERSION 0.8.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(CSP_WITH_CUDA "Build optional CUDA probe + minimal verification kernel" OFF)

if(MSVC)
  add_compile_options(/W3 /utf-8)
else()
  add_compile_options(-Wall -Wextra -Wpedantic)
  # sqrt() never receives negative arguments in the solver; skipping the errno
  # slow path lets GCC/Clang emit a plain sqrtsd without the sqrt@plt branch.
  add_compile_options(-fno-math-errno)
endif()

# Short git hash for diagnostics (optional; falls back to "dev").
set(CSP_BUILD_GIT "dev")
find_package(Git QUIET)
if(GIT_FOUND)
  execute_process(
    COMMAND ${GIT_EXECUTABLE} rev-parse --short=12 HEAD
    WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
    OUTPUT_VARIABLE CSP_GIT_OUT
    OUTPUT_STRIP_TRAILING_WHITESPACE
    ERROR_QUIET
    RESULT_VARIABLE CSP_GIT_RES
  )
  if(CSP_GIT_RES EQUAL 0 AND NOT CSP_GIT_OUT STREQUAL "")
    set(CSP_BUILD_GIT "${CSP_GIT_OUT}")
  endif()
endif()

set(ENGINE_SOURCES
  core/src/json.cpp
  core/src/protocol.cpp
  core/src/memory_info.cpp
  physics/src/solver.cpp
  cache/src/cache.cpp
  gpu_cuda/src/gpu.cpp
  gpu_opencl/src/opencl_accel.cpp
  gpu_test/src/float_test_gpu.cpp
  garment/src/garment.cpp
  garment/src/dxf_spike.cpp
  ipc/src/transport_common.cpp
  ipc/src/server.cpp
  apps/cloth_engine/main.cpp
)

if(WIN32)
  list(APPEND ENGINE_SOURCES ipc/src/transport_win.cpp)
else()
  list(APPEND ENGINE_SOURCES ipc/src/transport_unix.cpp)
endif()

add_executable(cloth_engine ${ENGINE_SOURCES})

target_include_directories(cloth_engine PRIVATE
  ${CMAKE_CURRENT_SOURCE_DIR}/core/include
  ${CMAKE_CURRENT_SOURCE_DIR}/physics/include
  ${CMAKE_CURRENT_SOURCE_DIR}/ipc/include
  ${CMAKE_CURRENT_SOURCE_DIR}/cache/include
  ${CMAKE_CURRENT_SOURCE_DIR}/gpu/include
  ${CMAKE_CURRENT_SOURCE_DIR}/gpu_cuda/include
  ${CMAKE_CURRENT_SOURCE_DIR}/gpu_opencl/include
  ${CMAKE_CURRENT_SOURCE_DIR}/gpu_test/include
  ${CMAKE_CURRENT_SOURCE_DIR}/garment/include
)

if(UNIX)
  target_link_libraries(cloth_engine PRIVATE ${CMAKE_DL_LIBS})
endif()

target_compile_definitions(cloth_engine PRIVATE
  CSP_BUILD_GIT="${CSP_BUILD_GIT}"
  NOMINMAX
)

if(WIN32)
  target_compile_definitions(cloth_engine PRIVATE UNICODE _UNICODE)
endif()

if(CSP_WITH_CUDA)
  enable_language(CUDA)
  find_package(CUDAToolkit REQUIRED)
  target_compile_definitions(cloth_engine PRIVATE CSP_WITH_CUDA=1)
  target_sources(cloth_engine PRIVATE gpu_cuda/cuda/gpu_cuda.cu)
  target_link_libraries(cloth_engine PRIVATE CUDA::cudart)
  set_target_properties(cloth_engine PROPERTIES CUDA_STANDARD 17 CUDA_ARCHITECTURES "native")
endif()

set_target_properties(cloth_engine PROPERTIES
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin
  RUNTIME_OUTPUT_DIRECTORY_DEBUG ${CMAKE_BINARY_DIR}/bin
  RUNTIME_OUTPUT_DIRECTORY_RELEASE ${CMAKE_BINARY_DIR}/bin
)

include(CTest)
if(BUILD_TESTING)
  add_test(NAME cloth_engine_self_test COMMAND cloth_engine --self-test)
endif()

install(TARGETS cloth_engine RUNTIME DESTINATION bin)
