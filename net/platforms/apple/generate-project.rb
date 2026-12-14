#!/usr/bin/env ruby
# Generate the shared Swift host and its embedded packet-tunnel extension.
require 'fileutils'
require 'xcodeproj'

Dir.chdir(__dir__)
FileUtils.mkdir_p('generated')
project = Xcodeproj::Project.new('KeystonePeer.xcodeproj')
files = {}
[['iOS', :ios, '16.0'], ['Mac', :osx, '13.0']].each do |label, platform, minimum|
  mac = platform == :osx
  app_id = "org.keystone.net.#{label.downcase}"
  app = project.new_target(:application, "Keystone#{label}", platform, minimum)
  tunnel = project.new_target(:app_extension, "Keystone#{label}Tunnel", platform, minimum)

  [app, tunnel].each do |target|
    extension = target == tunnel
    nearby = !extension && ENV['KEYSTONE_NEARBY'] == '1'
    swift = ['../ios/KeystoneDeviceIdentity.swift', '../ios/KeystonePeerProfile.swift']
    swift += extension ? ['../ios/KeystonePacketSession.swift', '../ios/KeystonePacketTunnelProvider.swift'] :
                         ['KeystonePeerApp.swift', '../ios/KeystoneTunnelConfiguration.swift']
    swift += %w[NearbyLAN.swift NearbyHost.swift] if nearby
    target.add_file_references(swift.map { |path| files[path] ||= project.main_group.new_file(path) })
    frameworks = %w[NetworkExtension Security SystemConfiguration]
    frameworks << 'Network' if nearby
    frameworks.each do |name|
      framework = files[name] ||= project.frameworks_group.new_file("System/Library/Frameworks/#{name}.framework")
      framework.source_tree = 'SDKROOT'
      target.frameworks_build_phase.add_file_reference(framework, true)
    end
    group = '$(AppIdentifierPrefix)org.keystone.net.peer'
    entitlements = { 'keychain-access-groups' => [group],
                     'com.apple.developer.networking.networkextension' => ['packet-tunnel-provider'] }
    if mac
      entitlements['com.apple.security.app-sandbox'] = true
      if extension || nearby
        entitlements['com.apple.security.network.client'] = true
        entitlements['com.apple.security.network.server'] = true
      end
    elsif nearby
      entitlements['com.apple.developer.networking.multicast'] = true
    end
    info = {
      'CFBundleIdentifier' => '$(PRODUCT_BUNDLE_IDENTIFIER)', 'CFBundleName' => '$(PRODUCT_NAME)',
      'CFBundleExecutable' => '$(EXECUTABLE_NAME)', 'CFBundlePackageType' => extension ? 'XPC!' : 'APPL',
      'CFBundleInfoDictionaryVersion' => '6.0', 'CFBundleShortVersionString' => '0.1.0',
      'CFBundleVersion' => '1', 'KeystoneKeychainGroup' => group,
      'NSLocalNetworkUsageDescription' => 'Connect to the Keystone peer you configured.'
    }
    if nearby
      info['NSLocalNetworkUsageDescription'] = 'Connect to your configured peer or share your public device ID and discover other Keystone nodes on this local network.'
    end
    info['UILaunchScreen'] = {} unless mac || extension
    if extension
      info['NSExtension'] = { 'NSExtensionPointIdentifier' => 'com.apple.networkextension.packet-tunnel',
                              'NSExtensionPrincipalClass' => '$(PRODUCT_MODULE_NAME).KeystonePacketTunnelProvider' }
    end
    base = "generated/#{target.name}"
    Xcodeproj::Plist.write_to_path(info, "#{base}.plist")
    Xcodeproj::Plist.write_to_path(entitlements, "#{base}.entitlements")
    target.build_configurations.each do |config|
      settings = config.build_settings
      settings.merge!({
        'PRODUCT_BUNDLE_IDENTIFIER' => extension ? "#{app_id}.Tunnel" : app_id,
        'INFOPLIST_FILE' => "#{base}.plist", 'CODE_SIGN_ENTITLEMENTS' => "#{base}.entitlements",
        'GENERATE_INFOPLIST_FILE' => 'NO', 'ARCHS' => 'arm64', 'SWIFT_VERSION' => '5.0',
        'SWIFT_OBJC_BRIDGING_HEADER' => '$(SRCROOT)/../../crates/keystone-ffi/include/keystone_net.h',
        'LIBRARY_SEARCH_PATHS' => ['$(inherited)', '$(SRCROOT)/../../target/$(RUST_TRIPLE)/release'],
        'OTHER_LDFLAGS' => ['$(inherited)', '-lkeystone_ffi', '-lresolv', '-liconv'],
        'RUST_TRIPLE[sdk=macosx*]' => 'aarch64-apple-darwin',
        'RUST_TRIPLE[sdk=iphoneos*]' => 'aarch64-apple-ios',
        'RUST_TRIPLE[sdk=iphonesimulator*]' => 'aarch64-apple-ios-sim'
      })
      settings['APPLICATION_EXTENSION_API_ONLY'] = 'YES' if extension
      settings['SKIP_INSTALL'] = 'YES' if extension
      if nearby
        conditions = settings.fetch('SWIFT_ACTIVE_COMPILATION_CONDITIONS', '$(inherited)')
        settings['SWIFT_ACTIVE_COMPILATION_CONDITIONS'] = [*conditions, 'KEYSTONE_NEARBY']
      end
    end
  end
  app.add_dependency(tunnel)
  embed = app.new_copy_files_build_phase('Embed Packet Tunnel')
  embed.dst_subfolder_spec = '13'
  embed.add_file_reference(tunnel.product_reference).settings = { 'ATTRIBUTES' => ['RemoveHeadersOnCopy'] }
end
project.save
project.recreate_user_schemes
