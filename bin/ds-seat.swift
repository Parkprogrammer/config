// A login agent: tells ds whenever an app starts, so that an account's app copy started without
// its profile (from the Dock, or by its own updater) is put back on it. See "ds --seat".
import AppKit

let ds = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin/ds").path
let loud = ProcessInfo.processInfo.environment["DS_SEAT_DEBUG"] != nil
var told: [pid_t: Date] = [:]

func tell(_ note: Notification) {

    guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
          let path = app.bundleURL?.path else { return }

    if loud {
        print(note.name.rawValue, app.processIdentifier, path)
        fflush(stdout)
    }

    // An app is announced twice (about to start, started): ds hears of it once.
    if app.processIdentifier <= 0 || told[app.processIdentifier].map({ Date().timeIntervalSince($0) < 30 }) == true { return }

    told = told.filter { Date().timeIntervalSince($0.value) < 30 }
    told[app.processIdentifier] = Date()

    let task = Process()
    task.executableURL = URL(fileURLWithPath: ds)
    task.arguments = ["--seat", path, String(app.processIdentifier)]
    try? task.run()
}

for name in [NSWorkspace.willLaunchApplicationNotification, NSWorkspace.didLaunchApplicationNotification] {
    NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main, using: tell)
}

RunLoop.main.run()
