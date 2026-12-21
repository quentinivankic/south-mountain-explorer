import XCTest

/// Capture for the TrekDex 1.2 App Store screenshots (plan result, steps list,
/// live guide bar, lowered area sheet). Not a regression test: it only drives
/// the app and attaches screenshots. Launch arguments come from the optional
/// TEST_RUNNER_SHOTS_COMPLETED environment value (default 40).
final class AppStoreShotsV2Tests: XCTestCase {
    private let areaRowId = "area-progress-south-mountain-park-and-preserve-az"

    override func setUp() {
        super.setUp()
        continueAfterFailure = true
    }

    @MainActor
    func testCaptureV2Shots() {
        let completed = ProcessInfo.processInfo.environment["SHOTS_COMPLETED"] ?? "40"
        let app = XCUIApplication()
        app.launchArguments = ["--uitest-seed", "--uitest-completed", completed,
                               "--uitest-map-region", "33.343,-112.070,0.085,0.235"]
        app.launch()
        openArea(app)

        // Shot 4 first: the classic sheet lowered to the peek bar.
        swipeSheet(app, dy: 260)
        sleep(4)
        capture("04-area-lowered")
        dragCard(app, fromY: 0.925, toY: 0.5)

        // Plan a Hike result.
        let plan = app.buttons["area-plan-button"].firstMatch
        XCTAssertTrue(plan.waitForExistence(timeout: 30), "Plan a Hike button missing")
        tap(plan)
        let run = app.buttons["plan-run-button"].firstMatch
        XCTAssertTrue(run.waitForExistence(timeout: 30), "Plan run button missing")
        sleep(2)
        tap(run)
        let card = app.descendants(matching: .any)["plan-route-card"].firstMatch
        XCTAssertTrue(card.waitForExistence(timeout: 180), "No planned route")
        sleep(8)
        capture("01-plan-result")

        // Steps list: scrolling the card raises it to its large height, which
        // shows the numbered list but covers the map (the card has only two heights).
        dragCard(app, fromY: 0.74, toY: 0.5)
        capture("02-steps")
        for _ in 0..<3 { dragCard(app, fromY: 0.5, toY: 0.8) }
        sleep(2)

        // Guide: start the hike from the plan, fall back to Walk through.
        let start = app.buttons["plan-start-hike"].firstMatch
        var guided = false
        if start.exists {
            tap(start)
            dismissNotificationPrompt(app)
            let bar = app.descendants(matching: .any)["plan-guide-bar"].firstMatch
            guided = bar.waitForExistence(timeout: 30)
            print("SHOTS guide bar appeared=\(guided)")
        }
        if !guided {
            let walk = app.buttons["plan-walk-through"].firstMatch
            if walk.waitForExistence(timeout: 10) { tap(walk) }
            print("SHOTS fallback to Walk through")
        }
        if guided {
            tap(app.buttons["plan-guide-next"].firstMatch)
        }
        sleep(10)
        capture(guided ? "03-guide" : "03-guide-walkthrough")
    }

    // MARK: - Helpers

    private func openArea(_ app: XCUIApplication) {
        sleep(20)
        let stats = app.buttons["Stats"].firstMatch
        XCTAssertTrue(stats.waitForExistence(timeout: 30), "Stats tab missing")
        for _ in 1...4 where !stats.isSelected {
            stats.tap()
            sleep(3)
        }
        let row = app.descendants(matching: .any)[areaRowId].firstMatch
        var swipes = 0
        while !row.exists && swipes < 12 {
            app.swipeUp()
            swipes += 1
            sleep(1)
        }
        XCTAssertTrue(row.waitForExistence(timeout: 10), "Area row missing")
        tap(row)
        XCTAssertTrue(app.buttons["area-recenter-button"].firstMatch.waitForExistence(timeout: 60),
                      "Area never opened")
        sleep(10)
    }

    private func swipeSheet(_ app: XCUIApplication, dy: CGFloat) {
        let header = app.descendants(matching: .any)["area-header"].firstMatch
        let from = header.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.1))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: 0, dy: dy)),
                   withVelocity: 500, thenHoldForDuration: 0.2)
        sleep(3)
    }

    private func dragCard(_ app: XCUIApplication, fromY: CGFloat, toY: CGFloat) {
        let from = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: fromY))
        from.press(forDuration: 0.1, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: toY)),
                   withVelocity: 400, thenHoldForDuration: 0.3)
        sleep(4)
    }

    private func dismissNotificationPrompt(_ app: XCUIApplication) {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        for _ in 0..<10 {
            for host in [springboard, app] {
                let b = host.alerts.buttons["Don\u{2019}t Allow"].firstMatch
                let b2 = host.alerts.buttons["Don't Allow"].firstMatch
                if b.exists { b.tap(); print("SHOTS dismissed prompt"); sleep(2); return }
                if b2.exists { b2.tap(); print("SHOTS dismissed prompt"); sleep(2); return }
            }
            sleep(1)
        }
    }

    private func swipeCardUp(_ app: XCUIApplication) {
        let sv = app.scrollViews.containing(.any, identifier: "plan-route-card").firstMatch
        if sv.exists { sv.swipeUp(velocity: .slow) } else { app.scrollViews.firstMatch.swipeUp(velocity: .slow) }
        sleep(1)
    }

    private func tap(_ element: XCUIElement) {
        if element.isHittable {
            element.tap()
        } else {
            element.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        }
    }

    private func capture(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
