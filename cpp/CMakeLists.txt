cmake_minimum_required(VERSION 3.16)
project(busload_monitor LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

option(BUSLOAD_SANITIZE "Build with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)

add_library(busload_warnings INTERFACE)
target_compile_options(busload_warnings INTERFACE -Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror)
if(BUSLOAD_SANITIZE)
  target_compile_options(busload_warnings INTERFACE -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer)
  target_link_options(busload_warnings INTERFACE -fsanitize=address,undefined)
endif()

add_executable(busload-monitor src/busload_monitor.cpp)
target_include_directories(busload-monitor PRIVATE include)
target_link_libraries(busload-monitor PRIVATE busload_warnings)

enable_testing()
add_executable(frame_bits_test tests/frame_bits_test.cpp)
target_include_directories(frame_bits_test PRIVATE include)
target_link_libraries(frame_bits_test PRIVATE busload_warnings)
add_test(NAME frame_bits COMMAND frame_bits_test)

# can-utils' exact Classical CAN length, built only as a cross-check for the test suite.
set(BUSLOAD_REFERENCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../third_party/repo-can-utils)
add_executable(can_utils_reference ../tests/reference/can_utils_harness.c ${BUSLOAD_REFERENCE_DIR}/canframelen.c)
target_include_directories(can_utils_reference PRIVATE ${BUSLOAD_REFERENCE_DIR})
if(NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
  target_include_directories(can_utils_reference BEFORE PRIVATE ../tests/reference/shim)
endif()
