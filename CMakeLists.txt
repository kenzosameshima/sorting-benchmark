cmake_minimum_required(VERSION 3.21)
project(sorting_benchmark VERSION 2.1.0 LANGUAGES C CXX)

# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------
option(SB_STRICT "Enable extra warnings" OFF)
option(SB_SANITIZE "Enable AddressSanitizer + UndefinedBehaviorSanitizer" OFF)
option(SB_WERROR "Treat warnings as errors" ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

if(NOT CMAKE_C_COMPILER_ID MATCHES "^(GNU|Clang|AppleClang)$")
  message(WARNING
    "Compiler '${CMAKE_C_COMPILER_ID}' is untested. The benchmark supports GCC "
    "(MinGW/MSYS2/Linux) and Clang; MSVC is not supported yet.")
endif()

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF) # -std=c17, not gnu17

# C++ is used only for the std::sort / std::stable_sort baselines.
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_CXX_FLAGS_RELEASE "-O2")
set(CMAKE_CXX_FLAGS_DEBUG "-O0 -g")

# Results have always been measured with plain -O2 (no -DNDEBUG). CMake's
# default Release flags are -O3 -DNDEBUG, which would make new results
# incomparable with old ones, so pin them explicitly.
set(CMAKE_C_FLAGS_RELEASE "-O2")
set(CMAKE_C_FLAGS_DEBUG "-O0 -g")

# ---------------------------------------------------------------------------
# Warnings and sanitizers
# ---------------------------------------------------------------------------
set(SB_WARNINGS
  -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wshadow
  -Wformat=2 -Wcast-align -Wmissing-declarations -Wstrict-overflow=5 -Wundef)
if(SB_WERROR)
  list(APPEND SB_WARNINGS -Werror)
endif()

if(SB_STRICT)
  list(APPEND SB_WARNINGS
    -Wnull-dereference -Wdouble-promotion -Wimplicit-fallthrough -Wcast-qual
    -Wstrict-prototypes -Wmissing-prototypes -Werror=implicit-function-declaration)
  if(CMAKE_C_COMPILER_ID STREQUAL "GNU")
    list(APPEND SB_WARNINGS -Wduplicated-cond -Wduplicated-branches -Wlogical-op)
  endif()
endif()

set(SB_SANITIZER_FLAGS "")
if(SB_SANITIZE)
  # Without -fno-sanitize-recover UBSan only reports and the program still exits 0.
  set(SB_SANITIZER_FLAGS -fsanitize=address,undefined -fno-sanitize-recover=all
    -fstack-protector-strong)
endif()

# C flags recorded in the CSV "flags" column for a build type:
# "<std> <user> <build type> <warnings> <sanitizers>" with underscores for spaces.
# The user's flags can hold anything, but the result becomes a C string on a
# command line, so quotes, backslashes and other special characters also become
# underscores. Commas stay: the CSV writer quotes the field.
# Paths become PATH, because they can hold the user name and results are shared.
function(sb_recorded_flags config result)
  string(TOUPPER "${config}" config)
  string(STRIP "-std=c17 ${CMAKE_C_FLAGS} ${CMAKE_C_FLAGS_${config}} ${SB_WARNINGS} ${SB_SANITIZER_FLAGS}" flags)
  # Brackets and semicolons would break the list of words. A word can hold quoted spaces.
  string(REGEX REPLACE "[][]" "_" flags "${flags}")
  string(REPLACE ";" " " flags "${flags}")
  string(REGEX MATCHALL "(\\\\.|\"[^\"]*\"|'[^']*'|[^ \t\r\n])+" words "${flags}")
  set(flags "")
  foreach(word IN LISTS words)
    # From the first separator, drive letter or ~ up to "=", "," or the end of the word.
    string(REGEX REPLACE "[\"']?([A-Za-z]:[/\\]|/|\\\\[^\"' ]|~)[^=,]*" "PATH" word "${word}")
    string(APPEND flags " ${word}")
  endforeach()
  string(STRIP "${flags}" flags)
  string(REGEX REPLACE "[ \t\r\n]+" "_" flags "${flags}")
  string(REGEX REPLACE "[^A-Za-z0-9_=+,.:/@-]" "_" flags "${flags}")
  set(${result} "${flags}" PARENT_SCOPE)
endfunction()

# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
file(GLOB SB_CORE_SOURCES CONFIGURE_DEPENDS
  src/benchmark/*.c
  src/data/*.c
  src/metrics/*.c
  src/output/*.c)
list(APPEND SB_CORE_SOURCES src/utils.c)
file(GLOB SB_SORTING_SOURCES CONFIGURE_DEPENDS src/sorting/*.c src/sorting/*.cpp)

# The sorting sources are built twice: sb_core counts operations and
# sb_uncounted, without the counters, is what the benchmark times.
add_library(sb_uncounted OBJECT ${SB_SORTING_SOURCES})
target_compile_definitions(sb_uncounted PRIVATE SB_COUNTING=0)
add_library(sb_core STATIC ${SB_CORE_SOURCES} ${SB_SORTING_SOURCES} $<TARGET_OBJECTS:sb_uncounted>)
target_include_directories(sb_uncounted PRIVATE include)
target_include_directories(sb_core PUBLIC include)
# -Wstrict-prototypes / -Wmissing-prototypes are C-only: keep them off C++.
set(SB_CXX_WARNINGS ${SB_WARNINGS})
list(REMOVE_ITEM SB_CXX_WARNINGS -Wstrict-prototypes -Wmissing-prototypes
  -Werror=implicit-function-declaration)
foreach(target sb_uncounted sb_core)
  target_compile_options(${target} PUBLIC
    "$<$<COMPILE_LANGUAGE:C>:${SB_WARNINGS}>"
    "$<$<COMPILE_LANGUAGE:CXX>:${SB_CXX_WARNINGS}>"
    ${SB_SANITIZER_FLAGS})
endforeach()
target_link_options(sb_core PUBLIC ${SB_SANITIZER_FLAGS})
if(CMAKE_CONFIGURATION_TYPES) # a multi-config generator picks the build type when building
  set(SB_CONFIGS ${CMAKE_CONFIGURATION_TYPES})
else()
  set(SB_CONFIGS ${CMAKE_BUILD_TYPE})
endif()
message(STATUS "Compiler: ${CMAKE_C_COMPILER_ID} ${CMAKE_C_COMPILER_VERSION}")
foreach(config IN LISTS SB_CONFIGS)
  sb_recorded_flags(${config} SB_FLAGS_STRING)
  target_compile_definitions(sb_core PUBLIC
    "$<$<CONFIG:${config}>:COMPILATION_FLAGS=\"${SB_FLAGS_STRING}\">")
  message(STATUS "Build type: ${config}; flags recorded in CSV: ${SB_FLAGS_STRING}")
endforeach()
if(NOT WIN32)
  target_link_libraries(sb_core PUBLIC m)
endif()

add_executable(benchmark src/main.c)
target_link_libraries(benchmark PRIVATE sb_core)

add_executable(test_sorting tests/test_sorting.c)
target_link_libraries(test_sorting PRIVATE sb_core)

# ---------------------------------------------------------------------------
# Tests (ctest): unit + golden counters, and a tiny end-to-end smoke run.
# The smoke run writes results/ inside the build directory, never the source.
# ---------------------------------------------------------------------------
enable_testing()
add_test(NAME unit_tests COMMAND test_sorting)
add_test(NAME benchmark_smoke
  COMMAND benchmark --seed 42 --repetitions 2 --sizes 10,100 --dataset all
  WORKING_DIRECTORY ${CMAKE_BINARY_DIR})
set_tests_properties(benchmark_smoke PROPERTIES
  PASS_REGULAR_EXPRESSION "Experiments finished")

# Tests for the Python scripts (standard library only). Skipped when no
# interpreter is available so the C build never depends on Python.
find_package(Python3 COMPONENTS Interpreter QUIET)
if(Python3_Interpreter_FOUND)
  add_test(NAME report_scripts
    COMMAND ${Python3_EXECUTABLE} -m unittest discover
            -s ${CMAKE_CURRENT_SOURCE_DIR}/tests -p test_report.py)
  add_test(NAME run_suite_script
    COMMAND ${Python3_EXECUTABLE} -m unittest discover
            -s ${CMAKE_CURRENT_SOURCE_DIR}/tests -p test_run_suite.py)
  # It configures this project again, with the same compilers.
  set_tests_properties(run_suite_script PROPERTIES
    ENVIRONMENT "CC=${CMAKE_C_COMPILER};CXX=${CMAKE_CXX_COMPILER}")
  add_test(NAME benchmark_cli
    COMMAND ${Python3_EXECUTABLE} -B ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_cli.py)
  set_tests_properties(benchmark_cli PROPERTIES
    ENVIRONMENT "SB_BENCHMARK=$<TARGET_FILE:benchmark>")
else()
  message(STATUS "Python 3 not found: script and CLI tests are skipped")
endif()

# ---------------------------------------------------------------------------
# Developer tools: cmake --build <dir> --target format | format-check | lint
# ---------------------------------------------------------------------------
file(GLOB SB_FORMAT_FILES CONFIGURE_DEPENDS
  include/*.h src/*.c src/*/*.c src/*/*.cpp tests/*.c)
add_custom_target(format
  COMMAND clang-format -i ${SB_FORMAT_FILES}
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  COMMENT "clang-format (needs clang-format on PATH)")
# Fails, listing the offending lines, if any file differs from .clang-format. CI runs it.
add_custom_target(format-check
  COMMAND clang-format --dry-run --Werror ${SB_FORMAT_FILES}
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  COMMENT "clang-format check (needs clang-format on PATH)")
# Without -Iinclude cppcheck misses the project's types and reports every
# #include as missing; system headers are not needed for its analysis.
# --inline-suppr honours "// cppcheck-suppress <id>" comments, each with its reason.
add_custom_target(lint
  COMMAND cppcheck --enable=all --std=c17 -Iinclude --suppress=missingIncludeSystem
          --suppress=checkersReport --inline-suppr --error-exitcode=1 --quiet src/ tests/
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  COMMENT "cppcheck (needs cppcheck on PATH)")
