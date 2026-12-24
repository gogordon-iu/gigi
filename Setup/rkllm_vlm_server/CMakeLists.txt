cmake_minimum_required(VERSION 3.10)
project(gigi_vlm_bridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -O3 -Wall -fPIC")

set(MODEL_STAGE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../Resources/qwen3.5-0.8b-rk3588" CACHE PATH "Path to staged Qwen3.5-0.8B RK3588 assets")
set(RK_LIB_PATH "${MODEL_STAGE_DIR}/lib" CACHE PATH "Path to librkllmrt.so and librknnrt.so")
set(RK_INC_PATH "${MODEL_STAGE_DIR}/include" CACHE PATH "Path to rkllm.h and rknn_api.h")

find_package(PkgConfig REQUIRED)
pkg_check_modules(OPENCV REQUIRED opencv4)

add_library(gigi_vlm SHARED gigi_vlm_bridge.cpp)
target_include_directories(gigi_vlm PRIVATE ${RK_INC_PATH} ${OPENCV_INCLUDE_DIRS})
target_link_directories(gigi_vlm PRIVATE ${RK_LIB_PATH} ${OPENCV_LIBRARY_DIRS})
target_link_libraries(gigi_vlm PRIVATE
    ${OPENCV_LIBRARIES}
    "${RK_LIB_PATH}/librkllmrt.so"
    "${RK_LIB_PATH}/librknnrt.so"
    pthread
    dl
)
set_target_properties(gigi_vlm PROPERTIES
    BUILD_RPATH "${RK_LIB_PATH}"
    INSTALL_RPATH "${RK_LIB_PATH}"
)
