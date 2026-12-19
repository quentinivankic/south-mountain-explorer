import CoreGraphics

/// Pure rules for lowering and hiding the area screen's bottom sheet (phone
/// width only; the wide layout has a fixed side panel and none of this applies).
///
/// The sheet has three stops: a small peek (grab handle plus the header),
/// the fit stop and the browse stop. Hiding dismisses the sheet itself and
/// leaves a floating "Show list" button on the map. Everything here is a
/// function of plain values so it can be unit-tested without a window.
enum AreaSheetLowering {
    /// Visible height of the peek, from the physical screen bottom, at standard
    /// text sizes. Holds the grab handle, the area name and the summary line.
    static let peekVisibleHeight: CGFloat = 88
    /// The same at accessibility text sizes, where the header grows.
    static let peekVisibleHeightAccessibility: CGFloat = 132
    /// The same at the three largest accessibility text sizes.
    static let peekVisibleHeightLargestAccessibility: CGFloat = 176
    /// Smallest `.height()` value the peek detent may take.
    static let minPeekDetentHeight: CGFloat = 56
    /// Minimum tap size of every lower / hide / show control.
    static let minTapSize: CGFloat = 44

    /// The `.height()` value of the peek detent. The sheet's content ignores
    /// the bottom safe area, so the visible sheet is this plus the home
    /// indicator band; subtracting the band keeps the visible height constant
    /// across devices. A per-device constant, never measured, so comparing a
    /// detent against it is stable.
    static func peekDetentHeight(
        accessibility: Bool, largestAccessibility: Bool = false, bottomSafeInset: CGFloat
    ) -> CGFloat {
        let visible = largestAccessibility ? peekVisibleHeightLargestAccessibility
            : accessibility ? peekVisibleHeightAccessibility : peekVisibleHeight
        let inset = bottomSafeInset.isFinite ? max(bottomSafeInset, 0) : 0
        let raw = ((visible - inset) / 4).rounded(.down) * 4
        return max(raw, minPeekDetentHeight)
    }

    /// The sheet may be hidden only when nothing that presents from it is
    /// active. The Plan a Hike sheet, the collection, the summary, the share
    /// sheet and the report sheet are all presented from inside the trail sheet,
    /// so removing it would dismiss them. A recording keeps its dashboard (Stop,
    /// Pause, stats) in the sheet, so it can be lowered but never hidden.
    static func canHide(
        isWide: Bool,
        isRecording: Bool,
        nestedPresentationActive: Bool
    ) -> Bool {
        !isWide && !isRecording && !nestedPresentationActive
    }

    /// A swipe down past the peek hides the sheet. Allowed only from the peek
    /// and only when hiding is allowed; any other dismissal request (UIKit
    /// bouncing the sheet to present a dialog, for example) is ignored.
    static func acceptsSwipeDismiss(atPeek: Bool, canHide: Bool) -> Bool {
        atPeek && canHide
    }

    /// The fit stop re-follows its measured height only when the user is parked
    /// on it. Parked on the peek, a measurement must not lift the sheet.
    static func repointsFitStop(atMinStop: Bool, atPeek: Bool) -> Bool {
        atMinStop && !atPeek
    }

    /// True when something needs the sheet back on screen: a recording started,
    /// or a nested presentation was requested while the sheet was hidden.
    static func mustReveal(isRecording: Bool, nestedPresentationActive: Bool) -> Bool {
        isRecording || nestedPresentationActive
    }

    /// Whether picking a trail on the map should bring the sheet up to the fit
    /// stop so the trail card is visible: yes while it is peeking or hidden. No
    /// while browsing, or while recording, where the dashboard owns the fit stop.
    static func raisesForSelection(atPeek: Bool, hidden: Bool, isRecording: Bool) -> Bool {
        (atPeek || hidden) && !isRecording
    }
}
