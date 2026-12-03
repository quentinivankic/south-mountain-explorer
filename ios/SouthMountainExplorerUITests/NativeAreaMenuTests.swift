import XCTest
import UIKit

/// UI tests for the native area menu (beta), with its Settings toggle ON via
/// the `-summit:native-area-menu YES` launch argument. NOT part of the PR-gated
/// `ui-map-gestures` lane. The classic menu's tests (AreaMapGestureTests,
/// AreaSheetAuditTests) keep running unchanged with the toggle off.
///
/// Waiting follows AreaMapGestureTests: wait for elements, and sample the
/// screen until the map stops moving, instead of fixed sleeps after gestures.
/// Location permission is granted before the run with
/// `xcrun simctl privacy <udid> grant location com.southmountainexplorer.app`.
final class NativeAreaMenuTests: XCTestCase {
    private let areaRowId = "area-progress-south-mountain-park-and-preserve-az"

    @MainActor
    private func launchNative() -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--uitest-seed", "-summit:native-area-menu", "YES"]
        app.launch()
        openSouthMountain(app)
        // A recording left by an earlier run hides the actions; end it first.
        discardRecordingIfActive(app)
        // The native menu has no classic header; its list and actions are there.
        XCTAssertTrue(app.buttons["area-record-button"].firstMatch.waitForExistence(timeout: 60),
                      "Native area menu did not appear")
        XCTAssertFalse(app.descendants(matching: .any)["area-header"].firstMatch.exists,
                       "Classic header present: the native toggle did not take effect")
        return app
    }

    /// Stops and discards an active recording so the next test starts clean.
    @MainActor
    private func discardRecordingIfActive(_ app: XCUIApplication) {
        let stop = app.buttons["recording-stop-button"].firstMatch
        guard stop.waitForExistence(timeout: 5) else { return }
        tap(stop)
        for label in ["Stop & Discard", "Discard"] {
            let b = app.buttons[label].firstMatch
            if b.waitForExistence(timeout: 5) { b.tap() }
        }
        _ = app.buttons["area-record-button"].firstMatch.waitForExistence(timeout: 30)
    }

    /// The sheet's navigation bar, found by its toolbar buttons.
    private func sheetBar(_ app: XCUIApplication) -> XCUIElement {
        app.navigationBars.firstMatch
    }

    /// Swipes the sheet by its navigation bar until `done` holds (at most 4 tries).
    private func swipeSheet(_ app: XCUIApplication, dy: CGFloat, until done: () -> Bool) -> Bool {
        for _ in 0..<4 {
            let bar = sheetBar(app)
            guard bar.exists else { return done() }
            let from = bar.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.5))
            // Stay on screen: near the bottom of the window a long drag would end off it.
            let room = app.windows.firstMatch.frame.maxY - bar.frame.midY - 8
            let travel = dy > 0 ? min(dy, max(40, room)) : dy
            from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: 0, dy: travel)),
                       withVelocity: 800, thenHoldForDuration: 0.2)
            if done() { return true }
        }
        return false
    }

    /// The map pans at the medium stop, at the peek and while hidden, and
    /// Show list brings the sheet back.
    @MainActor
    func testNativeMapPansAtEveryStopAndShowListRestores() throws {
        let app = launchNative()
        let map = app.maps.firstMatch
        XCTAssertTrue(map.exists, "Area map missing")
        let probe = probePoint(app: app, map: map)
        let record = app.buttons["area-record-button"].firstMatch

        // Medium stop.
        var before = settledShot("native-0-medium", around: probe)
        drag(app, from: probe)
        var after = settledShot("native-1-medium-after-drag", around: probe)
        var moved = diff(before, after, around: probe)
        print("NATIVEMENU mediumDragDiff=\(moved)")
        XCTAssertGreaterThan(moved, 0.08, "Map did not pan at the medium stop")

        // Large stop: the sheet rises and the actions stay reachable.
        let mediumTop = record.frame.minY
        XCTAssertTrue(swipeSheet(app, dy: -300, until: { record.frame.minY < mediumTop - 40 }),
                      "Swiping up did not raise the sheet to the large stop")
        _ = shot("native-2-large")
        // And back to medium.
        XCTAssertTrue(swipeSheet(app, dy: 300, until: { record.frame.minY > mediumTop - 40 }),
                      "Swiping down did not return the sheet to the medium stop")

        // Lower. Every device skips the peek and goes straight to hidden (it would
        // cover the tab bar on phones and the rail on the folded Duo).
        let show = app.buttons["area-show-list-button"].firstMatch
        XCTAssertTrue(swipeSheet(app, dy: 300, until: { waitForGone(record, timeout: 3) || show.exists }),
                      "Swiping the sheet down did not lower it")
        var hidden = show.waitForExistence(timeout: 3)
        print("NATIVEMENU skipsPeek=\(hidden)")
        if !hidden {
            before = settledShot("native-3-peek", around: probe)
            drag(app, from: probe)
            after = settledShot("native-4-peek-after-drag", around: probe)
            moved = diff(before, after, around: probe)
            print("NATIVEMENU peekDragDiff=\(moved)")
            XCTAssertGreaterThan(moved, 0.08, "Map did not pan with the sheet lowered")
            // At the peek the sheet is mostly off screen: flick it down by the grabber.
            for _ in 0..<4 where !hidden {
                let grabber = app.buttons["Sheet Grabber"].firstMatch
                guard grabber.exists else { break }
                let from = grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
                from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: 0, dy: 60)),
                           withVelocity: 1500, thenHoldForDuration: 0.1)
                hidden = show.waitForExistence(timeout: 3)
            }
        }
        XCTAssertTrue(hidden, "Swiping down did not hide the sheet")
        XCTAssertTrue(show.isHittable, "Show list button not hittable when hidden")
        before = settledShot("native-5-hidden", around: probe)
        drag(app, from: probe)
        after = settledShot("native-6-hidden-after-drag", around: probe)
        moved = diff(before, after, around: probe)
        print("NATIVEMENU hiddenDragDiff=\(moved)")
        XCTAssertGreaterThan(moved, 0.08, "Map did not pan with the sheet hidden")

        // Way back.
        tap(show)
        XCTAssertTrue(record.waitForExistence(timeout: 30), "List did not come back after Show list")
        XCTAssertTrue(waitForGone(show, timeout: 20), "Show list still visible with the list open")
        _ = shot("native-7-restored")
    }

    /// Fully visible trail rows (select buttons inside the window).
    private func visibleTrailRows(_ app: XCUIApplication) -> Int {
        let win = app.windows.firstMatch.frame
        return app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'trail-select-'"))
            .allElementsBoundByIndex
            .filter { $0.exists && $0.frame.height > 0 && $0.frame.minY >= 0 && $0.frame.maxY <= win.maxY }
            .count
    }

    /// At the default stop at least 3 trail rows show without scrolling.
    @MainActor
    func testDefaultStopShowsAtLeastThreeTrailRows() throws {
        let app = launchNative()
        _ = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'trail-select-'"))
            .firstMatch.waitForExistence(timeout: 30)
        let rows = visibleTrailRows(app)
        let list = app.descendants(matching: .any)["trail-list-scroll"].firstMatch
        print("NATIVEMENU defaultRows=\(rows) listWidth=\(list.frame.width)")
        XCTAssertGreaterThanOrEqual(rows, 3, "Fewer than 3 trail rows at the default stop")
        _ = shot("native-default-rows")
    }

    /// Start a Hike begins a recording and the recording panel appears.
    @MainActor
    func testStartHikeOpensRecording() throws {
        let app = launchNative()
        addUIInterruptionMonitor(withDescription: "Location permission") { alert in
            for label in ["Allow While Using App", "Allow Once", "Allow"] {
                let b = alert.buttons[label]
                if b.exists { b.tap(); return true }
            }
            return false
        }
        let stop = app.buttons["recording-stop-button"].firstMatch
        for _ in 0..<3 where !stop.exists {
            tap(app.buttons["area-record-button"].firstMatch)
            if stop.waitForExistence(timeout: 15) { break }
            app.tap()  // lets the interruption monitor run
        }
        XCTAssertTrue(stop.waitForExistence(timeout: 30), "Recording panel did not appear after Start a Hike")
        _ = shot("native-start-hike")
        discardRecordingIfActive(app)
        XCTAssertTrue(app.buttons["area-record-button"].firstMatch.waitForExistence(timeout: 30),
                      "Actions did not return after the recording ended")
    }

    /// Plan a Hike opens the plan sheet.
    @MainActor
    func testPlanHikeOpensPlanSheet() throws {
        let app = launchNative()
        tap(app.buttons["area-plan-button"].firstMatch)
        let plan = app.descendants(matching: .any)["plan-run-button"].firstMatch
        XCTAssertTrue(plan.waitForExistence(timeout: 30), "Plan sheet did not open")
        _ = shot("native-plan-sheet")
    }

    /// Search Trails opens the stock search field, and typing filters the list.
    @MainActor
    func testSearchFiltersTheTrailList() throws {
        let app = launchNative()
        let rows = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Select Trail,"))
        XCTAssertTrue(rows.firstMatch.waitForExistence(timeout: 30), "No trail rows")
        XCTAssertEqual(app.buttons.matching(identifier: "area-search-button").count, 0,
                       "The duplicate Search Trails button is back")
        let field = app.searchFields.firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 30), "Search field did not appear")
        tap(field)
        field.typeText("zzzzqq")
        let none = NSPredicate(format: "count == 0")
        expectation(for: none, evaluatedWith: rows)
        waitForExpectations(timeout: 20)
        _ = shot("native-search-empty")
    }

    /// Tapping a trail selects it (detail opens) and re-frames the map.
    @MainActor
    func testSelectingATrailOpensDetailAndFramesMap() throws {
        let app = launchNative()
        let map = app.maps.firstMatch
        let probe = probePoint(app: app, map: map)
        let before = settledShot("native-select-0", around: probe)
        let select = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Select Trail,"))
            .allElementsBoundByIndex
            .first { $0.exists && $0.isHittable }
        guard let select else {
            XCTFail("No hittable Select Trail button")
            return
        }
        tap(select)
        let deselect = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Deselect Trail,")).firstMatch
        XCTAssertTrue(deselect.waitForExistence(timeout: 20), "Row did not show as selected")
        let detail = app.descendants(matching: .any).matching(
            NSPredicate(format: "identifier BEGINSWITH 'trail-profile-' OR identifier == 'selected-trail-parking-detail'")
        ).firstMatch
        XCTAssertTrue(detail.waitForExistence(timeout: 20), "Selected trail detail did not open")
        let after = settledShot("native-select-1", around: probe)
        let changed = diff(before, after, around: probe)
        print("NATIVEMENU selectDiff=\(changed)")
        XCTAssertGreaterThan(changed, 0.1, "Selecting a trail did not re-frame the map")
    }

    /// Stats tab, then the South Mountain Area Progress row, then wait for the
    /// Area map to open and settle.
    @MainActor
    private func openSouthMountain(_ app: XCUIApplication) {
        // Let the launch burst settle before the first accessibility query.
        sleep(20)
        let stats = app.buttons["Stats"].firstMatch
        XCTAssertTrue(stats.waitForExistence(timeout: 30), "Stats tab missing")
        for _ in 1...4 {
            stats.tap()
            sleep(4)
            if stats.isSelected { break }
        }
        let row = app.descendants(matching: .any)[areaRowId].firstMatch
        var swipes = 0
        while !row.exists && swipes < 12 {
            app.swipeUp()
            swipes += 1
            sleep(1)
        }
        XCTAssertTrue(row.waitForExistence(timeout: 10), "Area Progress row missing")
        tap(row)
        XCTAssertTrue(app.buttons["area-recenter-button"].firstMatch.waitForExistence(timeout: 60),
                      "Area never opened")
        // Trail geometry and the opening framing settle after the push.
        sleep(12)
    }

    /// A point well inside the visible map, clear of the sheet / side panel.
    private func probePoint(app: XCUIApplication, map: XCUIElement) -> CGPoint {
        let win = app.windows.firstMatch.frame
        let f = map.frame.intersection(win)
        return CGPoint(x: f.midX, y: f.minY + min(f.height, win.height) * 0.30)
    }

    private func drag(_ app: XCUIApplication, from probe: CGPoint) {
        let start = app.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: probe.x, dy: probe.y))
        start.press(forDuration: 0.1,
                    thenDragTo: start.withOffset(CGVector(dx: -150, dy: 110)),
                    withVelocity: 600, thenHoldForDuration: 0.3)
    }

    /// Waits until the element no longer exists or is no longer on screen.
    private func waitForGone(_ element: XCUIElement, timeout: TimeInterval) -> Bool {
        let window = XCUIApplication().windows.firstMatch.frame
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if !element.exists || !element.frame.intersects(window) { return true }
            Thread.sleep(forTimeInterval: 0.25)
        }
        return false
    }

    private func tap(_ element: XCUIElement) {
        if element.isHittable {
            element.tap()
        } else {
            element.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        }
    }

    /// Waits for the camera to stop moving after a gesture, then attaches the
    /// settled frame. Samples every 0.5 s and returns once two samples in a
    /// row match (< 1% changed pixels around `p`), after at least 1 s and at
    /// most 15 s. Replaces a fixed sleep so a slow runner can't measure a
    /// camera that is still animating, and a fast one doesn't wait for nothing.
    private func settledShot(_ name: String, around p: CGPoint) -> UIImage {
        Thread.sleep(forTimeInterval: 1.0)
        var last = XCUIScreen.main.screenshot().image
        let deadline = Date().addingTimeInterval(14)
        while Date() < deadline {
            Thread.sleep(forTimeInterval: 0.5)
            let next = XCUIScreen.main.screenshot().image
            let moving = diff(last, next, around: p)
            last = next
            if moving >= 0, moving < 0.01 { break }
        }
        return shot(name)
    }

    private func shot(_ name: String) -> UIImage {
        let s = XCUIScreen.main.screenshot()
        let a = XCTAttachment(screenshot: s)
        a.name = name
        a.lifetime = .keepAlways
        add(a)
        return s.image
    }

    /// Fraction of pixels (in a 240x160 pt box around `p`) whose RGB differ by > 24.
    private func diff(_ a: UIImage, _ b: UIImage, around p: CGPoint) -> Double {
        guard let ca = a.cgImage, let cb = b.cgImage else { return -1 }
        let scale = CGFloat(ca.width) / a.size.width
        let box = CGRect(x: (p.x - 120) * scale, y: (p.y - 80) * scale,
                         width: 240 * scale, height: 160 * scale)
            .intersection(CGRect(x: 0, y: 0, width: ca.width, height: ca.height)).integral
        guard let pa = rgba(ca, box), let pb = rgba(cb, box), pa.count == pb.count, !pa.isEmpty
        else { return -1 }
        var changed = 0
        var i = 0
        while i < pa.count {
            let d = abs(Int(pa[i]) - Int(pb[i])) + abs(Int(pa[i + 1]) - Int(pb[i + 1]))
                + abs(Int(pa[i + 2]) - Int(pb[i + 2]))
            if d > 24 { changed += 1 }
            i += 4
        }
        return Double(changed) / Double(pa.count / 4)
    }

    private func rgba(_ img: CGImage, _ r: CGRect) -> [UInt8]? {
        guard let crop = img.cropping(to: r) else { return nil }
        let w = crop.width, h = crop.height
        var buf = [UInt8](repeating: 0, count: w * h * 4)
        guard let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8,
                                  bytesPerRow: w * 4,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return nil }
        ctx.draw(crop, in: CGRect(x: 0, y: 0, width: w, height: h))
        return buf
    }
}

/// Screenshot and number capture for the space pass. Runs only when the
/// `SHOTS_DIR` environment variable is set (pass it as `TEST_RUNNER_SHOTS_DIR`).
extension NativeAreaMenuTests {
    @MainActor
    func testCaptureSpaceShots() throws {
        let env = ProcessInfo.processInfo.environment
        guard let dir = env["SHOTS_DIR"], let prefix = env["SHOTS_PREFIX"] else {
            throw XCTSkip("SHOTS_DIR not set")
        }
        let ax = env["SHOTS_AX"] == "1"
        continueAfterFailure = true
        let app = XCUIApplication()
        app.launchArguments = ["--uitest-seed", "-summit:native-area-menu", "YES"]
            + (env["SHOTS_REC"] == "1" ? ["--uitest-recording"] : [])
            + (ax ? ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] : [])
        app.launch()
        openSouthMountain(app)
        if !ax { discardRecordingIfActive(app) }
        func save(_ name: String) {
            Thread.sleep(forTimeInterval: 2)
            let data = XCUIScreen.main.screenshot().pngRepresentation
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            try? data.write(to: URL(fileURLWithPath: "\(dir)/\(prefix)-\(name).png"))
        }
        let rowPredicate = NSPredicate(format: "identifier BEGINSWITH 'trail-select-'")
        let list = app.descendants(matching: .any)["trail-list-scroll"].firstMatch
        if ax {
            if env["SHOTS_REC"] == "1" {
                _ = app.buttons["recording-stop-button"].firstMatch.waitForExistence(timeout: 20)
                save("ax-recording")
                return
            }
            save("ax-default")
            print("NUMBERS \(prefix) ax rows=\(captureRows(app)) width=\(list.frame.width)")
            let startAX = app.buttons["area-record-button"].firstMatch
            for _ in 0..<3 where startAX.exists && !startAX.isHittable { list.swipeUp() }
            if startAX.exists {
                tap(startAX)
                if app.buttons["recording-stop-button"].firstMatch.waitForExistence(timeout: 20) {
                    save("ax-recording")
                    discardRecordingIfActive(app)
                }
            }
            return
        }
        _ = app.buttons.matching(rowPredicate).firstMatch.waitForExistence(timeout: 30)
        save("default")
        print("NUMBERS \(prefix) default rows=\(captureRows(app)) width=\(list.frame.width) window=\(app.windows.firstMatch.frame.width)")
        // Lowered, then hidden.
        let winH = app.windows.firstMatch.frame.height
        _ = swipeSheet(app, dy: 200, until: {
            let g = app.buttons["Sheet Grabber"].firstMatch
            return !g.exists || g.frame.minY > winH * 0.6
        })
        save("lowered")
        let show = app.buttons["area-show-list-button"].firstMatch
        for _ in 0..<4 where !show.exists {
            let g = app.buttons["Sheet Grabber"].firstMatch
            guard g.exists else { break }
            let from = g.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: 0, dy: 60)),
                       withVelocity: 1500, thenHoldForDuration: 0.1)
            _ = show.waitForExistence(timeout: 3)
        }
        save("hidden")
        if show.exists { show.tap(); _ = app.buttons["area-record-button"].firstMatch.waitForExistence(timeout: 20) }
        // Selected trail (scroll first when the rows start below the fold).
        if captureRows(app) == 0 { list.swipeUp(); sleep(1) }
        if let row = app.buttons.matching(rowPredicate).allElementsBoundByIndex.first(where: { $0.exists && $0.isHittable }) {
            row.tap(); save("trail"); row.tap()
        }
        // Recording.
        app.launchArguments = app.launchArguments
        let start = app.buttons["area-record-button"].firstMatch
        if start.exists && start.isHittable {
            start.tap()
            if app.buttons["recording-stop-button"].firstMatch.waitForExistence(timeout: 20) {
                save("recording")
                discardRecordingIfActive(app)
            }
        }
        // Plan a Hike: form, result, collapsed.
        let plan = app.buttons["area-plan-button"].firstMatch
        if plan.waitForExistence(timeout: 10) {
            plan.tap()
            let run = app.descendants(matching: .any)["plan-run-button"].firstMatch
            if run.waitForExistence(timeout: 30) {
                save("plan-sheet")
                run.tap()
                sleep(25)
                save("plan-result")
                let grab = app.buttons["Sheet Grabber"].firstMatch
                if grab.exists {
                    let from = grab.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
                    from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: 0, dy: 500)),
                               withVelocity: 800, thenHoldForDuration: 0.2)
                    save("plan-collapsed")
                }
            }
        }
        _ = app.buttons["area-record-button"].firstMatch.waitForExistence(timeout: 20)
        // Search.
        let search = app.searchFields.firstMatch
        if search.exists {
            search.tap(); save("search")
            let cancel = app.buttons["Cancel"].firstMatch
            if cancel.waitForExistence(timeout: 3) { cancel.tap() }
            sleep(2)
        }
    }

    @MainActor
    private func captureRows(_ app: XCUIApplication) -> Int { visibleTrailRows(app) }
}
