// Local application for macOS UserNotifications. No account data or network traffic.
import AppKit
import UserNotifications

struct Command: Decodable {
    let action: String
    let keys: [String]?
    let port: Int?
    let at: Int?
    let deadline: Int?
    let label: String?
}

func finish(_ status: String, _ extra: [String: Any] = [:]) -> Never {
    let data = try! JSONSerialization.data(withJSONObject: extra.merging(["status": status]) { _, s in s })
    FileHandle.standardOutput.write(data)
    exit(0)
}

func identifiers(_ cmd: Command) -> [String] {
    guard let keys = cmd.keys, !keys.isEmpty, keys.allSatisfy({
        $0.utf8.count == 32 && $0.allSatisfy { "0123456789abcdef".contains($0) }
    }) else { finish("invalid") }
    return keys.map { "radar." + $0 }
}

func makeRequest(_ cmd: Command) -> UNNotificationRequest {
    let ids = identifiers(cmd)
    guard ids.count == 1, let port = cmd.port, [18553, 8550].contains(port),
          let at = cmd.at, let deadline = cmd.deadline, at < deadline else { finish("invalid") }
    let time = Date(timeIntervalSince1970: TimeInterval(at))
    guard time.timeIntervalSinceNow > 0 else { finish("past") }
    let label = (cmd.label ?? "").split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    let content = UNMutableNotificationContent()
    content.title = label.isEmpty ? "Пора вернуться к заданию" : String(label.prefix(80))
    let df = DateFormatter()
    df.locale = Locale(identifier: "ru_RU")
    df.dateFormat = "d MMMM, HH:mm"
    content.body = "Срок сдачи · " + df.string(from: Date(timeIntervalSince1970: TimeInterval(deadline)))
    content.sound = .default
    content.userInfo = ["port": port, "at": at]
    // Preserve the wall time selected in the same local calendar as the TG Radar archive.
    let calendar = Calendar(identifier: .gregorian)
    var components = calendar.dateComponents([.year, .month, .day, .hour, .minute, .second], from: time)
    components.calendar = calendar
    let trigger = UNCalendarNotificationTrigger(dateMatching: components, repeats: false)
    guard let next = trigger.nextTriggerDate(), abs(next.timeIntervalSince(time)) < 1 else { finish("past") }
    return UNNotificationRequest(identifier: ids[0], content: content, trigger: trigger)
}

func authorization(_ settings: UNNotificationSettings) -> String {
    switch settings.authorizationStatus {
    case .notDetermined: return "new"
    case .authorized: return settings.alertSetting == .enabled && settings.alertStyle != .none ? "ready" : "silent"
    case .provisional: return "silent"
    default: return "denied"
    }
}

final class Agent: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let center = UNUserNotificationCenter.current()
    var opened = false

    func applicationWillFinishLaunching(_ notification: Notification) {
        center.delegate = self
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        guard CommandLine.arguments.contains("--bridge") else {
            // Launch Services opens this same app when a notification is clicked.
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { if !self.opened { exit(0) } }
            return
        }
        let bytes = FileHandle.standardInput.readDataToEndOfFile()
        guard let cmd = try? JSONDecoder().decode(Command.self, from: bytes) else { finish("invalid") }
        if cmd.action == "check" {
            // Validate a real trigger without requesting permission or registering anything.
            let req = makeRequest(cmd)
            finish("checked", ["id": req.identifier, "at": req.content.userInfo["at"]!,
                               "sound": req.content.sound != nil, "title": req.content.title,
                               "repeats": req.trigger?.repeats ?? true])
        }
        Task { await run(cmd) }
    }

    func run(_ cmd: Command) async {
        // Inspect only the requested TG Radar ID. Never return other notifications or text.
        if cmd.action == "probe" {
            let ids = identifiers(cmd)
            guard ids.count == 1 else { finish("invalid") }
            if await center.deliveredNotifications().contains(where: { $0.request.identifier == ids[0] }) {
                finish("delivered")
            }
            if await center.pendingNotificationRequests().contains(where: { $0.identifier == ids[0] }) {
                finish("pending")
            }
            finish("absent")
        }
        if cmd.action == "cancel" {
            let ids = identifiers(cmd)
            center.removePendingNotificationRequests(withIdentifiers: ids)
            center.removeDeliveredNotifications(withIdentifiers: ids)
            for _ in 0..<8 {
                let pending = await center.pendingNotificationRequests()
                let shown = await center.deliveredNotifications()
                if !pending.contains(where: { ids.contains($0.identifier) }) &&
                    !shown.contains(where: { ids.contains($0.request.identifier) }) { finish("removed") }
                try? await Task.sleep(nanoseconds: 80_000_000)
            }
            finish("removeFailed")
        }
        var settings = await center.notificationSettings()
        if cmd.action == "authorize" && settings.authorizationStatus == .notDetermined {
            do {
                _ = try await center.requestAuthorization(options: [.alert, .sound])
                settings = await center.notificationSettings()
            } catch { finish("unavailable") }
        }
        let state = authorization(settings)
        if cmd.action == "status" || cmd.action == "authorize" {
            finish(state, ["sound": settings.soundSetting == .enabled,
                           "persistent": settings.alertStyle == .alert])
        }
        guard cmd.action == "schedule" else { finish("invalid") }
        guard state == "ready" else { finish(state) }
        let req = makeRequest(cmd)
        do {
            try await center.add(req)
        } catch { finish("failed") }
        for _ in 0..<8 {
            let pending = await center.pendingNotificationRequests()
            if let actual = pending.first(where: { $0.identifier == req.identifier }),
               actual.content.userInfo["at"] as? Int == cmd.at,
               actual.content.title == req.content.title {
                center.removeDeliveredNotifications(withIdentifiers: [req.identifier])
                finish("scheduled", ["id": actual.identifier, "at": cmd.at!])
            }
            try? await Task.sleep(nanoseconds: 80_000_000)
        }
        finish("unconfirmed")
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void) {
        completion([.banner, .list, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                didReceive response: UNNotificationResponse,
                                withCompletionHandler completion: @escaping () -> Void) {
        let port = response.notification.request.content.userInfo["port"] as? Int
        DispatchQueue.main.async {
            if response.actionIdentifier == UNNotificationDefaultActionIdentifier,
               let port = port, [8550, 18553].contains(port),
               let url = URL(string: "http://127.0.0.1:\(port)/dashboard/reminder") {
                self.opened = true
                NSWorkspace.shared.open(url)
            }
            completion()
            if !CommandLine.arguments.contains("--bridge") {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { exit(0) }
            }
        }
    }
}

let app = NSApplication.shared
let delegate = Agent()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
