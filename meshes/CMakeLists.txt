cmake_minimum_required(VERSION 3.14)
project(nifconv CXX)
set(CMAKE_CXX_STANDARD 17)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# nifly (GPL-3.0) does the work. Point NIFLY_DIR at a clone, or let CMake fetch the commit this was tested with.
set(NIFLY_DIR "" CACHE PATH "An existing clone of github.com/ousnius/nifly")
if(NIFLY_DIR)
  add_subdirectory(${NIFLY_DIR} nifly)
else()
  include(FetchContent)
  FetchContent_Declare(nifly
    GIT_REPOSITORY https://github.com/ousnius/nifly.git
    GIT_TAG 108d7d6168aae5dbbc4bd7169b70fbdc8fa5f515)
  FetchContent_MakeAvailable(nifly)
endif()

add_executable(nifconv nifconv.cpp)
target_link_libraries(nifconv PRIVATE nifly)
