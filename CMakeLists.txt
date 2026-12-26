cmake_minimum_required(VERSION 3.24)
project(PS3Native LANGUAGES C)

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED YES)
set(CMAKE_C_EXTENSIONS OFF)
if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    # Host/core code gets warnings; iOS shell build stays as-is so
    # a warning never blocks the unsigned IPA.
    add_compile_options(
        $<$<COMPILE_LANGUAGE:C>:-Wall>
        $<$<COMPILE_LANGUAGE:C>:-Wextra>)
endif()

add_library(psnative_core STATIC src/psnative.c)
target_include_directories(psnative_core PUBLIC include)

if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    enable_language(Swift)
    set(CMAKE_Swift_LANGUAGE_VERSION 5)

    add_executable(PS3Native MACOSX_BUNDLE
        templates/ios-app/PS3NativeApp.swift
        templates/ios-app/ContentView.swift
        templates/ios-app/MetalProofView.swift
        templates/ios-app/GameScreenView.swift
        templates/ios-app/AudioProof.swift
        templates/ios-app/TextureFormats.swift
        templates/ios-app/PersistentLog.swift
        templates/ios-app/GuestLoader.swift
        templates/ios-app/HostBridge.swift
        templates/ios-app/SettingsStore.swift
        templates/ios-app/GameInfo.swift
        templates/ios-app/SettingsView.swift
        templates/ios-app/PerfStats.swift
        templates/ios-app/icons/AppIcon120.png
        templates/ios-app/icons/AppIcon180.png
        templates/ios-app/icons/AppIcon152.png
        templates/ios-app/icons/AppIcon167.png
        templates/ios-app/icons/AppIcon1024.png
    )
    set_source_files_properties(
        templates/ios-app/icons/AppIcon120.png
        templates/ios-app/icons/AppIcon180.png
        templates/ios-app/icons/AppIcon152.png
        templates/ios-app/icons/AppIcon167.png
        templates/ios-app/icons/AppIcon1024.png
        PROPERTIES MACOSX_PACKAGE_LOCATION Resources
    )
    target_link_libraries(PS3Native PRIVATE
        psnative_core
        "-framework UIKit"
        "-framework Metal"
        "-framework MetalKit"
        "-framework AVFoundation"
        "-framework GameController"
    )
    set_target_properties(PS3Native PROPERTIES
        MACOSX_BUNDLE_INFO_PLIST "${CMAKE_CURRENT_SOURCE_DIR}/templates/ios-app/Info.plist"
        XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED NO
        XCODE_ATTRIBUTE_CODE_SIGN_ENTITLEMENTS "${CMAKE_CURRENT_SOURCE_DIR}/templates/ios-app/PS3Native.entitlements"
        XCODE_ATTRIBUTE_SWIFT_VERSION "5.0"
        XCODE_ATTRIBUTE_PRODUCT_BUNDLE_IDENTIFIER "com.banana.ps3native.phase0"
        XCODE_ATTRIBUTE_TARGETED_DEVICE_FAMILY "1,2"
        XCODE_ATTRIBUTE_IPHONEOS_DEPLOYMENT_TARGET "17.0"
        OSX_DEPLOYMENT_TARGET "17.0"
    )
else()
    enable_testing()
    add_executable(test_psnative tests/test_psnative.c)
    target_link_libraries(test_psnative PRIVATE psnative_core)
    add_test(NAME psnative_synthetic_proof COMMAND test_psnative)

    # SDL shim harness (audio lock/flush, controller refcount).
    # -idirafter: system headers win, stub SDL2/bridge headers are
    # found after them (stub include dir first would shadow stdio).
    if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
        add_executable(test_sdl_shim
            tests/sdl_shim_harness.c app/stubs/sdl_shim.c)
        target_compile_options(test_sdl_shim PRIVATE
            -idirafter ${CMAKE_CURRENT_SOURCE_DIR}/app/stubs/include)
        find_package(Threads REQUIRED)
        target_link_libraries(test_sdl_shim PRIVATE Threads::Threads)
        add_test(NAME sdl_shim COMMAND test_sdl_shim)
    endif()

    # Present harness needs upstream RSX sources next to the repo;
    # only wire it when they exist (builder checkout layout).
    set(_rsx_video ${CMAKE_CURRENT_SOURCE_DIR}/../upstream/ps3recomp/libs/video)
    if(EXISTS ${_rsx_video}/rsx_vertex_fetch.c)
        add_executable(test_guest_present
            tests/guest_present_harness.c
            app/guest_present.c
            ${_rsx_video}/rsx_vertex_fetch.c
            ${_rsx_video}/rsx_texture_layout.c)
        target_include_directories(test_guest_present PRIVATE
            app ${_rsx_video}
            ${CMAKE_CURRENT_SOURCE_DIR}/../upstream/ps3recomp/include)
        add_test(NAME guest_present COMMAND test_guest_present)
    endif()
endif()
