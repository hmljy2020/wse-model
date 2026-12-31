cmake_minimum_required(VERSION 3.25)
project(WseSsm LANGUAGES NONE)
include(CTest)
find_package(Python3 3.11 REQUIRED COMPONENTS Interpreter)
set(WSE_JOBS 8 CACHE STRING "Parallel compile jobs per toolchain")
set(pyc "${CMAKE_CURRENT_SOURCE_DIR}/../../external/pyCircuit")
set(ssm "${CMAKE_CURRENT_SOURCE_DIR}/external/SuperScalarModel")
set(out "${CMAKE_CURRENT_BINARY_DIR}")
foreach(src IN ITEMS "${pyc}" "${ssm}")
    if(NOT EXISTS "${src}/CMakeLists.txt")
        message(FATAL_ERROR "Missing ${src}. Run git submodule update --init")
    endif()
endforeach()
set(sdk_args)
foreach(name LLVM_DIR MLIR_DIR zstd_LIBRARY zstd_INCLUDE_DIR CMAKE_PREFIX_PATH)
    if(DEFINED ${name})
        list(APPEND sdk_args "-D${name}=${${name}}")
    elseif(DEFINED ENV{${name}})
        list(APPEND sdk_args "-D${name}=$ENV{${name}}")
    endif()
endforeach()
# Always let the two upstream build systems check their own dependencies.
add_custom_target(sdk
    COMMAND ${CMAKE_COMMAND} -S "${pyc}" -B "${out}/pyc" -G Ninja
        -DCMAKE_BUILD_TYPE=Release "-DCMAKE_INSTALL_PREFIX=${out}/sdk"
        "-DPython3_EXECUTABLE=${Python3_EXECUTABLE}"
        -DPYC_PACKAGE_BUNDLE_RUNTIME_DEPS=OFF ${sdk_args}
    COMMAND ${CMAKE_COMMAND} --build "${out}/pyc" -j ${WSE_JOBS} --target install
    USES_TERMINAL VERBATIM)

# Keep upstream CMake logic in its own source tree. Only the private copy
# receives the generic external instruction channel.
set(root "${CMAKE_CURRENT_SOURCE_DIR}")
add_custom_target(simulators ALL
    COMMAND "${Python3_EXECUTABLE}" "${root}/scripts/native_ssm.py" "${out}/ssm-src"
    COMMAND ${CMAKE_COMMAND} -S "${out}/ssm-src" -B "${out}/gfsim" -G Ninja
        -DCMAKE_BUILD_TYPE=Release -DBUILD_GFSIM_CORE=ON -DDISABLE_DEBUG_SYMBOLS=ON
        "-DWSE_ROOT=${root}" "-DWSE_BUILD=${out}" "-DPython3_EXECUTABLE=${Python3_EXECUTABLE}"
        "-DCMAKE_PROJECT_blockisa-model_INCLUDE=${root}/cmake/inject.cmake"
        "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=${out}/bin"
        "-DCMAKE_LIBRARY_OUTPUT_DIRECTORY=${out}/lib" "-DCMAKE_ARCHIVE_OUTPUT_DIRECTORY=${out}/lib"
    COMMAND ${CMAKE_COMMAND} --build "${out}/gfsim" -j ${WSE_JOBS} --target wse
    DEPENDS sdk USES_TERMINAL VERBATIM)

add_test(NAME memory COMMAND "${out}/bin/wse-memory")
add_test(NAME protocol COMMAND "${out}/bin/wse-protocol")
add_test(NAME ssm COMMAND ${CMAKE_CTEST_COMMAND} --test-dir "${out}/gfsim"
    --output-on-failure --no-tests=error -R "^gfsim_core_(boot|wrapper)$")
add_test(NAME direct_boot COMMAND "${out}/bin/wse-3x3" --nodes 1 --four-pe
    "${ssm}/common_inc/superscalarNpuSim/testdata/matmul_fp8_directboot.elf")
set_tests_properties(direct_boot PROPERTIES ENVIRONMENT "GFSIM_CORE_PMU_REPORT=0")

function(python_test name script)
    add_test(NAME "${name}" COMMAND "${Python3_EXECUTABLE}" "${root}/${script}" ${ARGN})
    set_tests_properties("${name}" PROPERTIES ENVIRONMENT "WSE_BUILD=${out}")
endfunction()
python_test(roundtrip scripts/test.py --jobs 2 --roundtrip --check-serial)
python_test(exchange scripts/test.py --jobs 2 --exchange 2 --check-serial)
python_test(threads tests/native.py)
python_test(pressure tests/native_pressure.py)
