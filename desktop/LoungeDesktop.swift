import AppKit
import CharCore
import CharObservations
import Darwin
import NodeBridge

private struct SessionLocator: Codable, Equatable {
    let taskId: String
    let repositoryId: String
    let sessionId: String
    let dispatchId: String?
    let runId: String?
    let codexThreadId: String?
}

private struct CodexStop: Encodable {
    let thread: String
    let at: Int64
    let cwd: String
    let journal: String
    let reason: StopReason

    init?(_ event: ObservationEvent) {
        guard case .stopped(let reason) = event.state,
              let cwd = event.target.projectPath, let journal = event.target.sourcePath else { return nil }
        self.thread = event.key.nativeID
        self.at = Int64(event.timestamp.timeIntervalSince1970 * 1000)
        self.cwd = cwd
        self.journal = journal
        self.reason = reason
    }
}

private actor CodexObservationWorker {
    private struct Request: Encodable {
        let method = "cuckoo.observe"
        let params: CodexStop
    }

    private let poller: LocalObservationPoller
    private let endpoint: String

    init(endpoint: String) {
        self.endpoint = endpoint
        let environment = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser
        let native = environment["CODEX_HOME"].flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0) }
            ?? home.appendingPathComponent(".codex")
        poller = LocalObservationPoller(claudeProjectsRoot: home.appendingPathComponent(".claude/projects"),
                                       codexSessionsRoot: native.resolvingSymlinksInPath().appendingPathComponent("sessions"))
    }

    func run() async {
        poller.setEnabledWorkEnds([.codexCLI])
        poller.start()
        while !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 750_000_000)
            if Task.isCancelled { return }
            for stop in poller.poll().compactMap(CodexStop.init) {
                send(stop)
            }
        }
    }

    private func send(_ stop: CodexStop) {
        guard let payload = try? JSONEncoder().encode(Request(params: stop)) else { return }
        let stream = socket(AF_UNIX, SOCK_STREAM, 0)
        guard stream >= 0 else { return }
        defer { close(stream) }
        var enabled: Int32 = 1
        setsockopt(stream, SOL_SOCKET, SO_NOSIGPIPE, &enabled, socklen_t(MemoryLayout<Int32>.size))
        var timeout = timeval(tv_sec: 1, tv_usec: 0)
        setsockopt(stream, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let path = endpoint.utf8CString
        guard path.count <= MemoryLayout.size(ofValue: address.sun_path) else { return }
        withUnsafeMutableBytes(of: &address.sun_path) { destination in
            path.withUnsafeBytes { destination.copyBytes(from: $0) }
        }
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(stream, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { return }
        var line = payload
        line.append(10)
        line.withUnsafeBytes { bytes in
            guard let start = bytes.baseAddress else { return }
            var offset = 0
            while offset < bytes.count {
                let written = Darwin.write(stream, start + offset, bytes.count - offset)
                if written <= 0 { return }
                offset += written
            }
        }
    }
}

private struct CuckooNotice: Decodable {
    let id: String
    let at: Double
    let reason: StopReason
    let locator: SessionLocator
    let label: String
    let projectPath: String
}

private struct DesktopMessage: Decodable {
    let ready: Int32?
    let notice: CuckooNotice?
}

private func receiveDesktopMessage(_ message: UnsafePointer<CChar>?) {
    guard let message else { return }
    let data = Data(String(cString: message).utf8)
    DispatchQueue.main.async { LoungeDesktop.shared.receive(data) }
}

@MainActor final class LoungeDesktop: NSObject, NSApplicationDelegate {
    static let shared = LoungeDesktop()
    static let workEnd = WorkEnd(rawValue: "Lounge")!
    static let terminalID = "com.apple.Terminal"

    private let args = CommandLine.arguments
    var state: URL { URL(fileURLWithPath: args[3], isDirectory: true).appendingPathComponent("cuckoo", isDirectory: true) }
    private var runtime: CompanionRuntime?
    private var observation: Task<Void, Never>?
    private var notices: [String: CuckooNotice] = [:]
    private var nodeReady = false
    private var nodeStopped = false
    private var quitRequested = false
    private var exitCode: Int32 = 1

    static func run() -> Int32 {
        let desktop = shared
        guard desktop.args.count == 7,
              let fd = ProcessInfo.processInfo.environment["LOUNGE_OWNER_FD"].flatMap(Int32.init),
              fcntl(fd, F_SETFD, FD_CLOEXEC) == 0 else {
            fputs("Start the development app with lounge --source task desktop.\n", stderr)
            return 2
        }
        unsetenv("LOUNGE_OWNER_FD")
        umask(0o077)
        let application = NSApplication.shared
        application.delegate = desktop
        application.setActivationPolicy(.accessory)
        application.run()
        return desktop.exitCode
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let companion = CompanionRuntime()
        runtime = companion
        companion.start()
        fputs("Cuckoo AppKit pid=\(getpid()) main=\(Thread.isMainThread) skin=\(companion.selectedSkinID)\n", stderr)
        DispatchQueue.global(qos: .userInitiated).async {
            let code = CommandLine.arguments.withCStringArray { argv in
                LoungeRunNode(CommandLine.argc, argv, receiveDesktopMessage)
            }
            DispatchQueue.main.async { LoungeDesktop.shared.didStopNode(code) }
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if nodeStopped { return .terminateNow }
        quitRequested = true
        if nodeReady { kill(getpid(), SIGTERM) }
        return .terminateLater
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    private func didStopNode(_ code: Int32) {
        observation?.cancel()
        nodeStopped = true
        exitCode = code
        runtime?.capabilityHost?.stopAll()
        if quitRequested { NSApp.reply(toApplicationShouldTerminate: true) }
        else { NSApp.terminate(nil) }
    }

    fileprivate func receive(_ data: Data) {
        guard let message = try? JSONDecoder().decode(DesktopMessage.self, from: data) else {
            fputs("Cuckoo could not decode a task daemon message.\n", stderr)
            return
        }
        if let pid = message.ready {
            fputs("Cuckoo Node pid=\(pid)\n", stderr)
            nodeReady = true
            if quitRequested { kill(getpid(), SIGTERM) }
            else if observation == nil {
                let worker = CodexObservationWorker(endpoint: args[2])
                observation = Task { await worker.run() }
            }
        }
        guard let notice = message.notice, let runtime else { return }
        // Char groups successive stops by native session, even when the task
        // emits several independently persisted notices.
        let session = notice.locator.sessionId
        if let previous = notices[session], previous.id == notice.id || previous.at > notice.at { return }
        notices[session] = notice
        let key = SessionKey(workEnd: Self.workEnd, nativeID: session)
        let target = SessionTarget(bundleIdentifier: Self.terminalID, sessionName: notice.label, projectPath: notice.projectPath)
        let timestamp = Date(timeIntervalSince1970: notice.at / 1000)
        runtime.router.ingest([
            ObservationEvent(key: key, target: target, timestamp: timestamp, state: .running),
            ObservationEvent(key: key, target: target, timestamp: timestamp, state: .stopped(notice.reason))
        ])
        runtime.router.advance(to: Date())
        runtime.publish()
    }

    func visit(_ session: String) async -> NavigationOutcome {
        guard let locator = notices[session]?.locator,
              let terminal = NSWorkspace.shared.urlForApplication(withBundleIdentifier: Self.terminalID),
              let encoded = try? JSONEncoder().encode(locator) else { return .unavailable }
        let base = state.appendingPathComponent("visit-\(UUID().uuidString)")
        let command = base.appendingPathExtension("command")
        let ack = base.appendingPathExtension("json")
        // The Terminal may be an existing process. Pass only layout settings,
        // never provider credentials or the daemon's whole environment.
        let environment = ProcessInfo.processInfo.environment
        let exports = ["PATH", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"]
            .map { "export \($0)=\(Self.quote(environment[$0] ?? ""))" }
            + ["export LOUNGE_CUCKOO_VISIT=\(Self.quote(ack.path))"]
            + ["export LOUNGE_CUCKOO_LOCATOR=\(Self.quote(String(decoding: encoded, as: UTF8.self)))"]
        var arguments = [args[4], "--home", args[5]]
        if args[6] == "source" { arguments.append("--source") }
        arguments += ["task", "connect", locator.taskId]
        let script = (["#!/bin/sh", "rm -f -- \"$0\""] + exports + ["exec " + arguments.map(Self.quote).joined(separator: " "), ""])
            .joined(separator: "\n")
        defer {
            try? FileManager.default.removeItem(at: command)
            try? FileManager.default.removeItem(at: ack)
        }
        do {
            try Data(script.utf8).write(to: command, options: .withoutOverwriting)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: command.path)
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.activates = true
            let app = try await NSWorkspace.shared.open([command], withApplicationAt: terminal, configuration: configuration)
            let deadline = ContinuousClock.now + .seconds(6)
            while ContinuousClock.now < deadline {
                if let bytes = try? Data(contentsOf: ack),
                   let connected = try? JSONDecoder().decode(SessionLocator.self, from: bytes),
                   connected == locator, NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier {
                    return .exact
                }
                try await Task.sleep(nanoseconds: 50_000_000)
            }
        } catch {
            fputs("Cuckoo could not open the task terminal: \(error)\n", stderr)
        }
        return .unavailable
    }

    private static func quote(_ argument: String) -> String {
        "'" + argument.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}

private extension Array where Element == String {
    func withCStringArray<T>(_ body: (UnsafePointer<UnsafePointer<CChar>?>) -> T) -> T {
        let strings = map { strdup($0) }
        defer { strings.forEach { free($0) } }
        let pointers: [UnsafePointer<CChar>?] = strings.map { UnsafePointer($0) }
        return pointers.withUnsafeBufferPointer { body($0.baseAddress!) }
    }
}
