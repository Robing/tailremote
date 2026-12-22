#!/usr/bin/env python3
"""
macOS 12 (Intel x86_64) 兼容补丁 —— 在 CI 里对 tailremote 源码做最小改动，使其能以
macOS 12.3 为部署目标编译并运行。

上游要求 macOS 13+，原因有三类：
  A. Package/构建目标写死 13.0
  B. ScreenCaptureKit 音频捕获 API (capturesAudio 等) —— macOS 13+
  C. SMAppService (开机自启 / 锁屏输入守护进程) —— macOS 13+

补丁策略：不动架构，B 类功能关闭；C 类在 macOS 12 上改用传统 LaunchDaemon 安装方式
（/Library/LaunchDaemons + launchctl bootstrap，仍复用 --daemon 守护进程本体）。
功能代价：macOS 12 上没有远程声音、没有开机自启；远程解锁可用。

用法：python3 .github/patches/macos12-intel.py <仓库根目录>
"""
import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
MACOS = ROOT / "macos"
SOURCES = MACOS / "Sources" / "TailRemote"

# 降级后的部署目标。12.3 是 ScreenCaptureKit 引入的版本，低于它连屏幕捕获都没有。
DEPLOY_TARGET = "12.3"

changes: list[str] = []


def edit(path: Path, old: str, new: str, label: str, *, required: bool = True) -> None:
    """精确替换一段文本。找不到锚点即报错，避免静默漏改。"""
    if not path.exists():
        raise SystemExit(f"[FATAL] 文件不存在: {path}")
    text = path.read_text()
    if old not in text:
        msg = f"[MISS] {label}: 未找到锚点\n  file: {path}\n  anchor: {old[:120]!r}"
        if required:
            raise SystemExit(msg)
        print(f"  (skip) {label}")
        return
    if text.count(old) > 1:
        raise SystemExit(f"[AMBIGUOUS] {label}: 锚点出现 {text.count(old)} 次\n  file: {path}")
    path.write_text(text.replace(old, new, 1))
    changes.append(label)
    print(f"  [ok] {label}")


print(f"仓库根目录: {ROOT}")
print(f"部署目标降级为 macOS {DEPLOY_TARGET}\n")

# ---------------------------------------------------------------- A. 部署目标
print("A. 部署目标")

edit(
    MACOS / "Package.swift",
    "platforms: [.macOS(.v13)],",
    f'platforms: [.macOS("{DEPLOY_TARGET}")],',
    "Package.swift: platforms .v13 -> .v12.3",
)

edit(
    MACOS / "build.sh",
    '-Xlinker -platform_version -Xlinker macos -Xlinker 13.0 -Xlinker "$sdk_version"',
    f'-Xlinker -platform_version -Xlinker macos -Xlinker {DEPLOY_TARGET} -Xlinker "$sdk_version"',
    "build.sh: -platform_version 13.0 -> 12.3",
)

edit(
    MACOS / "Packaging" / "Info.plist",
    "<key>LSMinimumSystemVersion</key>\n    <string>13.0</string>",
    f"<key>LSMinimumSystemVersion</key>\n    <string>{DEPLOY_TARGET}</string>",
    "Info.plist: LSMinimumSystemVersion 13.0 -> 12.3",
)

# 12 上没有 NSAudioCaptureUsageDescription 对应的能力，删掉避免弹无意义授权框
plist = MACOS / "Packaging" / "Info.plist"
text = plist.read_text()
text = re.sub(
    r"\s*<key>NSAudioCaptureUsageDescription</key>\s*<string>.*?</string>",
    "",
    text,
    flags=re.S,
)
plist.write_text(text)
changes.append("Info.plist: 移除 NSAudioCaptureUsageDescription")
print("  [ok] Info.plist: 移除 NSAudioCaptureUsageDescription")

# ------------------------------------------------- B. ScreenCaptureKit 音频
print("\nB. ScreenCaptureKit 音频捕获 (macOS 13+)")

AUDIO = SOURCES / "Media" / "TailRTCBackend+Audio.swift"

# B1. SCStreamOutputType.audio 是 macOS 13+，回调里加可用性判断
edit(
    AUDIO,
    "    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {\n"
    "        guard type == .audio,",
    "    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {\n"
    "        guard #available(macOS 13.0, *), type == .audio,",
    "Audio: SCStreamOutputType.audio 加 #available 守卫",
)

# B2. 整个系统音频捕获任务包进 #available
edit(
    AUDIO,
    "        hasAudio = true\n"
    "        guard useSystemAudioCapture, systemAudioCaptureTask == nil else { return }\n"
    "        let output = TailRTCSystemAudioOutput { [weak self] pcm in\n"
    "            self?.pushAudioPCM(pcm, hostTime: 0)\n"
    "        }\n"
    "        systemAudioOutput = output\n"
    "        systemAudioCaptureTask = Task {",
    "        hasAudio = true\n"
    "        guard useSystemAudioCapture, systemAudioCaptureTask == nil else { return }\n"
    "        // 系统音频捕获依赖 SCStreamConfiguration.capturesAudio (macOS 13+)\n"
    "        guard #available(macOS 13.0, *) else {\n"
    '            NSLog("TailRemote: system audio capture unavailable on this macOS version")\n'
    "            hasAudio = false\n"
    "            return\n"
    "        }\n"
    "        let output = TailRTCSystemAudioOutput { [weak self] pcm in\n"
    "            self?.pushAudioPCM(pcm, hostTime: 0)\n"
    "        }\n"
    "        systemAudioOutput = output\n"
    "        systemAudioCaptureTask = Task {",
    "Audio: enableAudioPipeline 加 macOS 13 可用性守卫",
)

# B3. 停止捕获里的 removeStreamOutput(type: .audio) 同样是 13+
edit(
    AUDIO,
    "    private func stopSystemAudioCapture() {\n"
    "        let output = systemAudioOutput",
    "    private func stopSystemAudioCapture() {\n"
    "        guard #available(macOS 13.0, *) else {\n"
    "            systemAudioCaptureTask = nil\n"
    "            systemAudioOutput = nil\n"
    "            return\n"
    "        }\n"
    "        let output = systemAudioOutput",
    "Audio: stopSystemAudioCapture 加 macOS 13 可用性守卫",
)

# ------------------------------------------------------- C. SMAppService
print("\nC. SMAppService (macOS 13+)")

DAEMON = SOURCES / "Platform" / "PrivilegedInputDaemon.swift"

# C1. 把 socketDirectory / socketPath 从 enum 里挪出来 —— 它们是纯常量，不需要
#     SMAppService，放在被 @available 标记的类型里会连带要求 connectLocked() 也加守卫。
edit(
    DAEMON,
    "    static let plistName = \"com.reddawn.tailremote.daemon.plist\"\n"
    "    nonisolated static let socketDirectory = \"/var/run/tailremote\"\n"
    "    nonisolated static let socketPath = \"/var/run/tailremote/input.sock\"\n"
    "\n"
    "    static var service: SMAppService {\n"
    "        SMAppService.daemon(plistName: plistName)\n"
    "    }\n"
    "\n"
    "    static var isEnabled: Bool {\n"
    "        service.status == .enabled\n"
    "    }\n"
    "\n"
    "    static func setEnabled(_ enabled: Bool) throws {",
    "    static let plistName = \"com.reddawn.tailremote.daemon.plist\"\n"
    "\n"
    "    static var service: SMAppService {\n"
    "        SMAppService.daemon(plistName: plistName)\n"
    "    }\n"
    "\n"
    "    static var isEnabled: Bool {\n"
    "        service.status == .enabled\n"
    "    }\n"
    "\n"
    "    static func setEnabled(_ enabled: Bool) throws {",
    "Daemon: 从 PrivilegedDaemonService 中移除 socket 常量",
)

# 紧接着在 enum 之前插入一个不带可用性限制的常量 enum，供所有调用点无条件使用
edit(
    DAEMON,
    "/// Manages the embedded SMAppService LaunchDaemon used to inject HID events on the macOS Lock Screen.\n"
    "@MainActor\n"
    "enum PrivilegedDaemonService {",
    "/// Socket paths shared by the client and the root daemon. Kept outside\n"
    "/// `PrivilegedDaemonService` so callers on macOS 12 can use them without\n"
    "/// availability guards.\n"
    "enum PrivilegedDaemonSocket {\n"
    "    nonisolated static let directory = \"/var/run/tailremote\"\n"
    "    nonisolated static let path = \"/var/run/tailremote/input.sock\"\n"
    "}\n"
    "\n"
    "/// Manages the embedded SMAppService LaunchDaemon used to inject HID events on the macOS Lock Screen.\n"
    "@available(macOS 13.0, *)\n"
    "@MainActor\n"
    "enum PrivilegedDaemonService {",
    "Daemon: 新增 PrivilegedDaemonSocket 并标记 PrivilegedDaemonService 为 macOS 13+",
)

# 三个 socket 常量引用点改用新 enum
edit(
    DAEMON,
    "        let path = PrivilegedDaemonService.socketPath\n"
    "        let maxLen = MemoryLayout.size(ofValue: addr.sun_path)",
    "        let path = PrivilegedDaemonSocket.path\n"
    "        let maxLen = MemoryLayout.size(ofValue: addr.sun_path)",
    "Daemon: connectLocked() 改用 PrivilegedDaemonSocket.path",
)

edit(
    DAEMON,
    "        let dir = PrivilegedDaemonService.socketDirectory\n"
    "        mkdir(dir, 0o755)",
    "        let dir = PrivilegedDaemonSocket.directory\n"
    "        mkdir(dir, 0o755)",
    "Daemon: run() 改用 PrivilegedDaemonSocket.directory",
)

edit(
    DAEMON,
    "        let path = PrivilegedDaemonService.socketPath\n"
    "        unlink(path)",
    "        let path = PrivilegedDaemonSocket.path\n"
    "        unlink(path)",
    "Daemon: run() 改用 PrivilegedDaemonSocket.path",
)

# C3. HubViewModel 的两处状态读取
HUB = SOURCES / "UI" / "HubViewModel.swift"

edit(
    HUB,
    "            launchAtLogin = SMAppService.mainApp.status == .enabled\n"
    "            lockScreenAccess = PrivilegedDaemonService.isEnabled",
    "            if #available(macOS 13.0, *) {\n"
    "                launchAtLogin = SMAppService.mainApp.status == .enabled\n"
    "                lockScreenAccess = PrivilegedDaemonService.isEnabled\n"
    "            } else {\n"
    "                launchAtLogin = false\n"
    "                lockScreenAccess = CompatPrivilegedDaemonService.isEnabled\n"
    "            }",
    "HubViewModel: refreshLocal() 的 SMAppService/daemon 状态加守卫",
)

edit(
    HUB,
    "            do {\n"
    "                if enabled { try SMAppService.mainApp.register() }\n"
    "                else { try await SMAppService.mainApp.unregister() }\n"
    "            } catch {",
    "            do {\n"
    "                if #available(macOS 13.0, *) {\n"
    "                    if enabled { try SMAppService.mainApp.register() }\n"
    "                    else { try await SMAppService.mainApp.unregister() }\n"
    "                }\n"
    "            } catch {",
    "HubViewModel: setLaunchAtLogin() 加可用性守卫",
)

edit(
    HUB,
    "            do {\n"
    "                try PrivilegedDaemonService.setEnabled(enabled)\n"
    "            } catch {",
    "            do {\n"
    "                if #available(macOS 13.0, *) {\n"
    "                    try PrivilegedDaemonService.setEnabled(enabled)\n"
    "                } else {\n"
    "                    try CompatPrivilegedDaemonService.setEnabled(enabled)\n"
    "                }\n"
    "            } catch {",
    "HubViewModel: setLockScreenAccess() 加可用性守卫（macOS 12 走 CompatPrivilegedDaemonService）",
)

# C4. App.swift 启动时自动注册登录项
APP = SOURCES / "App.swift"

edit(
    APP,
    "        if !uiTestMode && !defaults.bool(forKey: \"ConfiguredLoginItem\") {\n"
    "            let loginItem = SMAppService.mainApp",
    "        if #available(macOS 13.0, *), !uiTestMode && !defaults.bool(forKey: \"ConfiguredLoginItem\") {\n"
    "            let loginItem = SMAppService.mainApp",
    "App.swift: 登录项自动注册加可用性守卫",
)

# C5. HostController 的 status 字典 —— 先算成局部变量，避免在 [String: Any] 字面量里
#     塞闭包产生类型歧义。
HOST = SOURCES / "HostController.swift"

edit(
    HOST,
    "        let permissions = PlatformPermissions.status()\n"
    "        let localLANs = WakeOnLAN.activeLANInterfaces()\n"
    "        var status: [String: Any] = [",
    "        let permissions = PlatformPermissions.status()\n"
    "        let localLANs = WakeOnLAN.activeLANInterfaces()\n"
    "        var launchAtLoginEnabled = false\n"
    "        if #available(macOS 13.0, *) {\n"
    "            launchAtLoginEnabled = SMAppService.mainApp.status == .enabled\n"
    "        }\n"
    "        var status: [String: Any] = [",
    "HostController: 提取 launchAtLoginEnabled 局部变量",
)

edit(
    HOST,
    '            "launchAtLogin": SMAppService.mainApp.status == .enabled,',
    '            "launchAtLogin": launchAtLoginEnabled,',
    "HostController: status 字典改用局部变量",
)

# ------------------------------------------- D. macOS 13+ 标准库 / 系统 API
print("\nD. macOS 13+ 标准库 / 系统 API")

# 这些 API 在 Swift 标准库/系统框架里标了 @available(macOS 13.0, *)，没法用 #available 包
# （调用点分散在十几处、且 Duration 出现在属性/参数类型上），统一替换成注入的 shim：
#   Duration                      -> CompatDuration
#   Task.sleep(for:)              -> compatSleep(_:)
#   OSAllocatedUnfairLock         -> 按 State 类型分开的非泛型锁类（见 D3/D5）
#   URL.appending(path:)          -> URL.appendingPathComponent(_:)

SWIFT_FILES = sorted(SOURCES.rglob("*.swift"))


def sub_files(pattern: str, repl: str, expected: int, label: str, files=None) -> None:
    """正则替换；命中总数必须等于 expected，否则报错退出。"""
    rx = re.compile(pattern)
    hit = 0
    for f in (files if files is not None else SWIFT_FILES):
        text = f.read_text()
        new, n = rx.subn(repl, text)
        if n:
            f.write_text(new)
            hit += n
    if hit != expected:
        raise SystemExit(f"[MISS] {label}: 期望 {expected} 处，实际命中 {hit} 处")
    changes.append(label)
    print(f"  [ok] {label} ({hit} 处)")


# D1. Task.sleep(for:) 是 macOS 13+；兼容版 compatSleep 用 Task.sleep(nanoseconds:)（10.15+）
sub_files(r"Task\.sleep\(for:\s*", "compatSleep(", 12, "Task.sleep(for:) -> compatSleep()")

# D2. Duration 类型只出现在 TSAccess.swift
sub_files(
    r"\bDuration\b",
    "CompatDuration",
    18,
    "TSAccess.swift: Duration -> CompatDuration",
    files=[SOURCES / "TSAccess.swift"],
)

# D3. OSAllocatedUnfairLock（os 框架，macOS 13+）
#     不能用一个 `CompatUnfairLock<State>` 泛型类当替身：本 app 其它地方没有任何泛型类型，
#     Swift 6.1 编出来的泛型类元数据在 macOS 12 的 libswiftCore 上会崩在
#     _swift_getGenericMetadata（泛型上下文指针为空）。改成 5 个按 State 写死的非泛型锁类。
TRANSFER = SOURCES / "Platform" / "PlatformTransfer.swift"
PACER = SOURCES / "TailHTTP.swift"

# State 类型原本是 private 嵌套结构，文件级锁类引用它们需要放宽到 internal
edit(
    TRANSFER,
    "    private struct DirReservationEntry {",
    "    struct DirReservationEntry {",
    "PlatformTransfer: DirReservationEntry 放宽为 internal",
)
edit(
    TRANSFER,
    "    private struct ProbedFolderEntry {",
    "    struct ProbedFolderEntry {",
    "PlatformTransfer: ProbedFolderEntry 放宽为 internal",
)
edit(
    TRANSFER,
    "    private struct CacheState {",
    "    struct CacheState {",
    "PlatformTransfer: CacheState 放宽为 internal",
)
edit(
    PACER,
    "    private struct State {",
    "    struct State {",
    "HTTPTransferPacer: State 放宽为 internal",
)

sub_files(
    r"OSAllocatedUnfairLock\(initialState: CacheState\(\)\)",
    "CompatCacheStateLock()",
    1,
    "PlatformTransfer: cacheLock -> CompatCacheStateLock",
)
sub_files(
    r"OSAllocatedUnfairLock\(initialState: State\(\)\)",
    "CompatPacerStateLock()",
    1,
    "TailHTTP: state -> CompatPacerStateLock",
)
sub_files(
    r"OSAllocatedUnfairLock\(initialState: VideoStats\(\)\)",
    "CompatVideoStatsLock()",
    1,
    "TailRTCBackend: statsLock -> CompatVideoStatsLock",
)
sub_files(
    r"OSAllocatedUnfairLock\(initialState: UInt64\(0\)\)",
    "CompatUInt64Lock(initialState: 0)",
    1,
    "TailRTCBackend: livenessLock -> CompatUInt64Lock",
)
sub_files(
    r"OSAllocatedUnfairLock\(initialState: false\)",
    "CompatBoolLock(initialState: false)",
    2,
    "released / pacerActive -> CompatBoolLock",
)

# D4. URL.appending(path:) 是 macOS 13+（settings.json 的两处引用）
sub_files(
    r'appending\(path: "TailRemote/settings\.json"\)',
    'appendingPathComponent("TailRemote/settings.json")',
    2,
    "URL.appending(path:) -> appendingPathComponent()",
)

# E. 避免把「非 class 的 Swift 结构体数组/集合」桥接给 Objective-C。
#    macOS 12 自带的 Swift 5.7 运行时处理 Swift 6.1 编译器为 NSAppearance.Name /
#    URLResourceKey 等导入类型生成的 synthesized retroactive conformance 时，会在
#    swift_conformsToProtocol -> _getWitnessTable 里解引用空指针（SIGSEGV at 0x0）。
#    触发条件是 ObjC API 遍历桥接后的 Swift 数组、运行时去查元素类型的
#    _ObjectiveCBridgeable witness；改成不经过数组桥接的等价写法即可绕开。

# E1. HubTheme.isDark：bestMatch(from: [.darkAqua, .aqua]) 会把 [NSAppearance.Name]
#     桥接成 NSArray 交给 -[NSAppearance bestMatchFromAppearancesWithNames:]，启动即崩。
edit(
    SOURCES / "UI" / "MainWindowComponents.swift",
    "    static func isDark(_ appearance: NSAppearance) -> Bool {\n"
    "        appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua\n"
    "    }",
    "    static func isDark(_ appearance: NSAppearance) -> Bool {\n"
    "        // macOS 12 + Swift 6.1: bestMatch(from: [NSAppearance.Name]) bridges a Swift\n"
    "        // array of structs to NSArray, which crashes the old runtime inside\n"
    "        // swift_conformsToProtocol. Read the appearance name string directly instead.\n"
    '        appearance.name.rawValue.lowercased().contains("dark")\n'
    "    }",
    "HubTheme.isDark: 不走 [NSAppearance.Name] 数组桥接",
)

# E2. pruneOldClipboardFiles：contentsOfDirectory(includingPropertiesForKeys: [.contentModificationDateKey])
#     和 resourceValues(forKeys: [.contentModificationDateKey]) 都是 [URLResourceKey] 数组桥接。
edit(
    TRANSFER,
    "        guard let items = try? FileManager.default.contentsOfDirectory(\n"
    "            at: dir, includingPropertiesForKeys: [.contentModificationDateKey], options: .skipsHiddenFiles\n"
    "        ) else { return }",
    "        guard let items = try? FileManager.default.contentsOfDirectory(\n"
    "            at: dir, includingPropertiesForKeys: nil, options: .skipsHiddenFiles\n"
    "        ) else { return }",
    "PlatformTransfer: contentsOfDirectory 去掉 [URLResourceKey] 桥接",
)
edit(
    TRANSFER,
    "            let mtime = (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast",
    "            let mtime = ((try? FileManager.default.attributesOfItem(atPath: url.path))?[.modificationDate] as? Date) ?? .distantPast",
    "PlatformTransfer: resourceValues(forKeys:) -> attributesOfItem",
)

# E3. validateLocalDirectoryURL：resourceValues(forKeys: [.isPackageKey]) -> NSWorkspace.isFilePackage
edit(
    SOURCES / "Platform" / "DropTargetProbe.swift",
    "        if rejectPackages,\n"
    "           (try? canonical.resourceValues(forKeys: [.isPackageKey]))?.isPackage == true {\n"
    "            return nil\n"
    "        }",
    "        if rejectPackages, NSWorkspace.shared.isFilePackage(atPath: canonical.path) {\n"
    "            return nil\n"
    "        }",
    "DropTargetProbe: resourceValues(isPackageKey) -> NSWorkspace.isFilePackage",
)

# E4. MainWindow.render：NSAttributedString(string:attributes:) 会把
#     [NSAttributedString.Key: Any] 字典桥接成 NSDictionary，键的桥接同样会走
#     swift_conformsToProtocol -> 旧运行时崩溃。改成直接设置按钮 title/font/颜色。
edit(
    SOURCES / "UI" / "MainWindow.swift",
    "        let checkboxAttrs: [NSAttributedString.Key: Any] = [\n"
    "            .font: NSFont.systemFont(ofSize: 12.5),\n"
    "            .foregroundColor: NSColor.secondaryLabelColor\n"
    "        ]\n"
    '        remoteUnlockCheckbox.attributedTitle = NSAttributedString(string: lang.t("footer.remoteUnlock"), attributes: checkboxAttrs)\n'
    "        remoteUnlockCheckbox.state = state.lockScreenAccess ? .on : .off\n"
    '        remoteUnlockCheckbox.toolTip = lang.t("footer.remoteUnlockHelp")\n'
    "\n"
    '        launchAtLoginCheckbox.attributedTitle = NSAttributedString(string: lang.t("footer.launchAtLogin"), attributes: checkboxAttrs)\n'
    "        launchAtLoginCheckbox.state = state.launchAtLogin ? .on : .off",
    "        // macOS 12 + Swift 6.1: NSAttributedString(string:attributes:) bridges\n"
    "        // [NSAttributedString.Key: Any] to NSDictionary, which crashes the old runtime\n"
    "        // inside swift_conformsToProtocol. Style the buttons directly instead.\n"
    "        let checkboxFont = NSFont.systemFont(ofSize: 12.5)\n"
    '        remoteUnlockCheckbox.title = lang.t("footer.remoteUnlock")\n'
    "        remoteUnlockCheckbox.font = checkboxFont\n"
    "        remoteUnlockCheckbox.contentTintColor = NSColor.secondaryLabelColor\n"
    "        remoteUnlockCheckbox.state = state.lockScreenAccess ? .on : .off\n"
    '        remoteUnlockCheckbox.toolTip = lang.t("footer.remoteUnlockHelp")\n'
    "\n"
    '        launchAtLoginCheckbox.title = lang.t("footer.launchAtLogin")\n'
    "        launchAtLoginCheckbox.font = checkboxFont\n"
    "        launchAtLoginCheckbox.contentTintColor = NSColor.secondaryLabelColor\n"
    "        launchAtLoginCheckbox.state = state.launchAtLogin ? .on : .off",
    "MainWindow: 去掉 [NSAttributedString.Key: Any] 属性字典桥接",
)

# F. 关键：去掉 -disable-preallocated-instantiation-caches。
#    release 构建脚本会自动探测并加上这个 frontend flag，它让编译器把每个一致性
#    GenericWitnessTable 的 PrivateData 指针写成 null（延迟实例化缓存放到全局）。
#    macOS 13+ 的 Swift 5.8+ 运行时支持 null（getCache 里有判空分支），但 macOS 12
#    自带的 Swift 5.7 运行时 getNondependentWitnessTable() 直接解引用 PrivateData，
#    读到 0x0 —— 这就是本次在 _getWitnessTable 反复 SIGSEGV 的根因（NSAppearance.Name
#    桥接、NSAttributedString.Key 桥接、TailHTTPServer: Actor 见证表全是同一个坑）。
#    去掉该 flag 后编译器会正常发射预分配缓存，旧运行时就不崩了。
edit(
    MACOS / "build.sh",
    "        -disable-preallocated-instantiation-caches \\\n",
    "",
    "build.sh: 移除 -disable-preallocated-instantiation-caches（旧运行时 PrivateData 不判空）",
)

# D5. 注入 shim 文件（SwiftPM 会自动编译 Sources/TailRemote 下的新文件）
COMPAT_FILE = SOURCES / "CompatMacOS12.swift"
COMPAT_FILE.write_text(
    """import Foundation

// macOS 12 compatibility shims.
// Generated by .github/patches/macos12-intel.py — do not edit in the upstream tree.
//
// These mirror APIs that Apple marks @available(macOS 13.0, *):
//   - Swift.Duration
//   - Task.sleep(for:)
//   - OSAllocatedUnfairLock
// and back them with macOS 10.15+ primitives (Task.sleep(nanoseconds:), NSLock).
//
// NOTE: everything here is deliberately non-generic. A generic `CompatUnfairLock<State>`
// class crashes on macOS 12's libswiftCore in _swift_getGenericMetadata at startup,
// because the generic context of the compiler-emitted class descriptor comes out empty.

/// Stand-in for Swift's `Duration` (macOS 13+).
struct CompatDuration: Sendable, Equatable {
    let nanoseconds: UInt64

    static func seconds(_ value: Int) -> CompatDuration {
        CompatDuration(nanoseconds: UInt64(max(0, value)) * 1_000_000_000)
    }

    static func milliseconds(_ value: Int) -> CompatDuration {
        CompatDuration(nanoseconds: UInt64(max(0, value)) * 1_000_000)
    }
}

/// Stand-in for `Task.sleep(for:)` (macOS 13+).
func compatSleep(_ duration: CompatDuration) async throws {
    try await Task.sleep(nanoseconds: duration.nanoseconds)
}

/// Non-generic stand-in for `OSAllocatedUnfairLock<PlatformTransfer.CacheState>`.
final class CompatCacheStateLock: @unchecked Sendable {
    private var state = PlatformTransfer.CacheState()
    private let lock = NSLock()

    func withLock<R>(_ body: (inout PlatformTransfer.CacheState) throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body(&state)
    }
}

/// Non-generic stand-in for `OSAllocatedUnfairLock<HTTPTransferPacer.State>`.
final class CompatPacerStateLock: @unchecked Sendable {
    private var state = HTTPTransferPacer.State()
    private let lock = NSLock()

    func withLock<R>(_ body: (inout HTTPTransferPacer.State) throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body(&state)
    }
}

/// Non-generic stand-in for `OSAllocatedUnfairLock<TailRTCSession.VideoStats>`.
final class CompatVideoStatsLock: @unchecked Sendable {
    private var state = TailRTCSession.VideoStats()
    private let lock = NSLock()

    func withLock<R>(_ body: (inout TailRTCSession.VideoStats) throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body(&state)
    }
}

/// Non-generic stand-in for `OSAllocatedUnfairLock<Bool>`.
final class CompatBoolLock: @unchecked Sendable {
    private var state: Bool
    private let lock = NSLock()

    init(initialState: Bool) {
        self.state = initialState
    }

    func withLock<R>(_ body: (inout Bool) throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body(&state)
    }
}

/// Non-generic stand-in for `OSAllocatedUnfairLock<UInt64>`.
final class CompatUInt64Lock: @unchecked Sendable {
    private var state: UInt64
    private let lock = NSLock()

    init(initialState: UInt64) {
        self.state = initialState
    }

    func withLock<R>(_ body: (inout UInt64) throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body(&state)
    }
}
"""
)
changes.append("注入 Sources/TailRemote/CompatMacOS12.swift")
print("  [ok] 注入 Sources/TailRemote/CompatMacOS12.swift")

# ------------------------------------------------- G. 远程解锁（锁屏输入注入）
print("\nG. 远程解锁: macOS 12 的传统 LaunchDaemon 安装方式")

# SMAppService.daemon 是 macOS 13+ API，但它本质只是「注册 bundle 内嵌的
# Contents/Library/LaunchDaemons/com.reddawn.tailremote.daemon.plist，以 root 运行」。
# macOS 12 上改用等价的老办法：把同一份任务写成 /Library/LaunchDaemons 下的 plist，
# 用 launchctl bootstrap system 加载；需要管理员权限时弹出系统授权对话框
# （osascript do shell script ... with administrator privileges）。
# 守护进程本体（--daemon 入口、socket、root 注入逻辑）完全复用，不做改动。
COMPAT_DAEMON = r'''import Foundation

/// macOS 12 fallback for `SMAppService.daemon`: registers the bundled executable
/// (`--daemon`) as a classic root LaunchDaemon under /Library/LaunchDaemons.
/// Installing/removing asks for administrator rights via the standard system
/// authorization dialog (osascript `do shell script ... with administrator privileges`).
enum CompatPrivilegedDaemonService {
    static let label = "com.reddawn.tailremote.daemon"
    static let plistPath = "/Library/LaunchDaemons/com.reddawn.tailremote.daemon.plist"

    static var isEnabled: Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: plistPath)
            && fm.fileExists(atPath: PrivilegedDaemonSocket.path)
    }

    static func setEnabled(_ enabled: Bool) throws {
        if enabled {
            try install()
        } else {
            try uninstall()
        }
    }

    private static func install() throws {
        let exe = Bundle.main.executableURL?.resolvingSymlinksInPath().path
            ?? "/Applications/TailRemote.app/Contents/MacOS/TailRemote"
        let plist = """
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
            <key>Label</key>
            <string>\(label)</string>
            <key>ProgramArguments</key>
            <array>
                <string>\(xmlEscaped(exe))</string>
                <string>--daemon</string>
            </array>
            <key>RunAtLoad</key>
            <true/>
            <key>KeepAlive</key>
            <true/>
        </dict>
        </plist>
        """
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("com.reddawn.tailremote.daemon.plist")
        try plist.write(to: tmp, atomically: true, encoding: .utf8)
        let script = [
            "/bin/mkdir -p /Library/LaunchDaemons",
            "/bin/cp \(shellQuoted(tmp.path)) \(shellQuoted(plistPath))",
            "/usr/sbin/chown root:wheel \(shellQuoted(plistPath))",
            "/bin/chmod 644 \(shellQuoted(plistPath))",
            "/bin/launchctl bootout system/\(label) >/dev/null 2>&1 || true",
            "/bin/launchctl enable system/\(label) >/dev/null 2>&1 || true",
            "/bin/launchctl bootstrap system \(shellQuoted(plistPath))",
        ].joined(separator: "\n")
        try runPrivileged(script)
        try? FileManager.default.removeItem(at: tmp)
        // Give launchd a moment to spawn the daemon and create its socket.
        var ready = false
        for _ in 0..<30 {
            if isEnabled { ready = true; break }
            Thread.sleep(forTimeInterval: 0.1)
        }
        if !ready {
            throw NSError(domain: label, code: 1, userInfo: [
                NSLocalizedDescriptionKey: "Launch daemon did not start; check Console for com.reddawn.tailremote.daemon",
            ])
        }
    }

    private static func uninstall() throws {
        let script = [
            "/bin/launchctl bootout system/\(label) >/dev/null 2>&1 || true",
            "/bin/rm -f \(shellQuoted(plistPath))",
            "/bin/rm -f \(shellQuoted(PrivilegedDaemonSocket.path))",
        ].joined(separator: "\n")
        try runPrivileged(script)
    }

    private static func runPrivileged(_ shellScript: String) throws {
        let escaped = shellScript
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        let source = "do shell script \"\(escaped)\" with administrator privileges"
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        proc.arguments = ["-e", source]
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        try proc.run()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else {
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            let message = String(data: errData, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            throw NSError(domain: label, code: Int(proc.terminationStatus), userInfo: [
                NSLocalizedDescriptionKey: message.isEmpty ? "Administrator authorization failed" : message,
            ])
        }
    }

    private static func shellQuoted(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    private static func xmlEscaped(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }
}
'''
(SOURCES / "CompatDaemonMacOS12.swift").write_text(COMPAT_DAEMON)
changes.append("注入 Sources/TailRemote/CompatDaemonMacOS12.swift（传统 LaunchDaemon 安装/卸载）")
print("  [ok] 注入 Sources/TailRemote/CompatDaemonMacOS12.swift")

print(f"\n共应用 {len(changes)} 处补丁:")
for c in changes:
    print(f"  - {c}")
print("\n完成。macOS 12 上失去的能力: 远程声音、开机自启（锁屏输入注入已用传统 LaunchDaemon 方案补回）。")
