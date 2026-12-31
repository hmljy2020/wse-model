cmake_minimum_required(VERSION 3.25)
find_package(pycircuit CONFIG REQUIRED COMPONENTS Runtime PATHS "${WSE_BUILD}/sdk" NO_DEFAULT_PATH)
find_package(Threads REQUIRED)
set(adapter "${WSE_ROOT}/model/adapters/pycircuit")
set(scripts "${WSE_ROOT}/scripts")

# Compile each pyCircuit top once. Arguments after shape are its ordered sources.
function(dut name shape)
    set(unit "${name}")
    set(headers)
    if(NOT name STREQUAL "node")
        string(APPEND unit "-${shape}")
        set(headers "${WSE_BUILD}/rtl/${unit}/ports.hpp")
    endif()
    set(dir "${WSE_BUILD}/rtl/${unit}")
    set(src "${dir}/cpp/sources/wse/${name}.cpp")
    set(inputs ${ARGN})
    list(TRANSFORM inputs PREPEND "${WSE_ROOT}/model/wse/")
    list(TRANSFORM inputs APPEND ".py")
    add_custom_command(OUTPUT "${src}"
        BYPRODUCTS ${headers} "${dir}/cpp/pycircuit_support.hpp" "${dir}/cpp/pycircuit_system.hpp"
                   "${dir}/cpp/sources/wse/${name}.hpp"
        COMMAND "${Python3_EXECUTABLE}" "${scripts}/compile.py" "${WSE_BUILD}" "${name}" "${shape}" ${inputs}
        DEPENDS ${inputs} "${scripts}/compile.py" "${scripts}/topology.py" "${scripts}/bindings.py"
                "${WSE_BUILD}/sdk/bin/pycircuit" "${WSE_BUILD}/sdk/bin/pycircuit-emit"
                "${WSE_ROOT}/../../external/pyCircuit/tests/compiler/lit/CodeGen/Inputs/unpack_bundle.py"
        VERBATIM)
    add_library(dut-${unit} STATIC "${src}" "${adapter}/${name}.cpp")
    target_compile_features(dut-${unit} PUBLIC cxx_std_20)
    target_include_directories(dut-${unit} PRIVATE "${dir}" "${dir}/cpp" "${WSE_ROOT}")
    target_compile_options(dut-${unit} PRIVATE -O1)
    target_link_libraries(dut-${unit} PUBLIC pycircuit::pyc6_runtime)
endfunction()

dut(node 3x3 isa router ssa sha bsp command dma cu ni sram node)
foreach(shape IN ITEMS 3x3 5x8)
    dut(mesh ${shape} router network)
    dut(barrier ${shape} bsp)
    add_library(fabric-${shape} STATIC "${adapter}/fabric.cpp")
    target_include_directories(fabric-${shape} PUBLIC "${WSE_ROOT}" "${WSE_BUILD}/rtl/node/cpp"
        "${CMAKE_SOURCE_DIR}/TimingSim/infra")
    target_link_libraries(fabric-${shape} PUBLIC dut-node dut-mesh-${shape} dut-barrier-${shape})
    add_executable(wse-${shape} "${WSE_ROOT}/model/system/simulator.cpp" "${WSE_ROOT}/model/adapters/ssm/core.cpp")
    target_link_libraries(wse-${shape} PRIVATE gfsim_core fabric-${shape} Threads::Threads)
endforeach()

add_executable(wse-memory "${WSE_ROOT}/tests/memory.cpp")
target_include_directories(wse-memory PRIVATE "${CMAKE_SOURCE_DIR}/common_inc")
target_link_libraries(wse-memory PRIVATE fabric-3x3)
add_executable(wse-protocol "${WSE_ROOT}/tests/protocol.cpp")
target_link_libraries(wse-protocol PRIVATE fabric-3x3)
add_executable(wse-native-matmul "${WSE_ROOT}/tests/native_matmul.cpp"
    "${CMAKE_SOURCE_DIR}/common_inc/tests/loopback/loopback_soc.cpp")
target_include_directories(wse-native-matmul PRIVATE "${CMAKE_SOURCE_DIR}/common_inc/tests/loopback")
target_link_libraries(wse-native-matmul PRIVATE gfsim_core)
add_custom_target(wse DEPENDS wse-3x3 wse-5x8 wse-memory wse-protocol wse-native-matmul
                  gfsim_core_boot_test gfsim_core_wrapper_test)
