# Keep SSM as the root project so its CMAKE_SOURCE_DIR continues to work.
add_subdirectory("${WSE_ROOT}/cmake" "${CMAKE_BINARY_DIR}/wse")
