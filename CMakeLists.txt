cmake_minimum_required(VERSION 3.24)
project(PS3Native LANGUAGES C)

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED YES)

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
    )
else()
    enable_testing()
    add_executable(test_psnative tests/test_psnative.c)
    target_link_libraries(test_psnative PRIVATE psnative_core)
    add_test(NAME psnative_synthetic_proof COMMAND test_psnative)
endif()
