import Foundation
import Security

// Include in both the signed application and its packet tunnel extension. Set
// KeystoneKeychainGroup in each Info.plist to their common entitled access group.
enum KeystoneDeviceIdentity {
    enum Failure: Error { case accessGroup, keychain(OSStatus), invalidSeed }

    private static func seed() throws -> Data {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "KeystoneKeychainGroup") as? String,
              !group.isEmpty else { throw Failure.accessGroup }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrAccessGroup as String: group,
            kSecAttrService as String: "org.keystone.net.identity",
            kSecAttrAccount as String: "ed25519-v1",
            kSecUseDataProtectionKeychain as String: true
        ]
        func lookup() throws -> Data? {
            var fetch = query
            fetch[kSecReturnData as String] = true
            fetch[kSecMatchLimit as String] = kSecMatchLimitOne
            var value: CFTypeRef?
            let status = SecItemCopyMatching(fetch as CFDictionary, &value)
            if status == errSecItemNotFound { return nil }
            guard status == errSecSuccess else { throw Failure.keychain(status) }
            guard let data = value as? Data, data.count == 32 else { throw Failure.invalidSeed }
            return data
        }
        if let stored = try lookup() { return stored }
        var fresh = Data(count: 32)
        let random = fresh.withUnsafeMutableBytes { bytes in
            SecRandomCopyBytes(kSecRandomDefault, bytes.count, bytes.baseAddress!)
        }
        guard random == errSecSuccess else { throw Failure.keychain(random) }
        var insert = query
        insert[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        insert[kSecValueData as String] = fresh
        let status = SecItemAdd(insert as CFDictionary, nil)
        if status == errSecSuccess { return fresh }
        if status == errSecDuplicateItem, let existing = try lookup() { return existing }
        throw Failure.keychain(status)
    }

    static func withSeed<T>(_ operation: (UnsafePointer<UInt8>, Int) throws -> T) throws -> T {
        var data = try seed()
        defer { data.resetBytes(in: data.startIndex..<data.endIndex) }
        return try data.withUnsafeBytes { bytes in
            try operation(bytes.bindMemory(to: UInt8.self).baseAddress!, bytes.count)
        }
    }

    // The containing app can display the public pin before either side starts.
    static func publicNodeID() throws -> String {
        try withSeed { raw, count in
            var id = [UInt8](repeating: 0, count: 64)
            let written = id.withUnsafeMutableBufferPointer {
                ks_v2_ip_id(raw, count, $0.baseAddress, $0.count)
            }
            guard written == id.count else { throw Failure.invalidSeed }
            return String(decoding: id, as: UTF8.self)
        }
    }
}
