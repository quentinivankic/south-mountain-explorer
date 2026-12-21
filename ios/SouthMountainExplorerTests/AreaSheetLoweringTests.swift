import CoreGraphics
import Testing
@testable import SouthMountainExplorer

struct AreaSheetLoweringTests {
    @Test func peekKeepsTheSameVisibleHeightAcrossDevices() {
        // Home-indicator phone (34 pt band) and a home-button device (no band).
        let withBand = AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: 34)
        let noBand = AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: 0)
        #expect(withBand == 56)  // clamped up to the minimum peek detent
        #expect(noBand == 88)
        #expect(withBand + 34 >= 88 && withBand + 34 <= 90)
    }

    @Test func accessibilityPeekIsTallerAndStaysAMultipleOfFour() {
        let std = AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: 34)
        let ax = AreaSheetLowering.peekDetentHeight(accessibility: true, bottomSafeInset: 34)
        #expect(ax > std)
        #expect(ax.truncatingRemainder(dividingBy: 4) == 0)
    }

    @Test func largestAccessibilityPeekIsTallestAndNeverShorterThanTheStandardPeek() {
        let std = AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: 34)
        let ax = AreaSheetLowering.peekDetentHeight(accessibility: true, bottomSafeInset: 34)
        let top = AreaSheetLowering.peekDetentHeight(
            accessibility: true, largestAccessibility: true, bottomSafeInset: 34)
        #expect(std < ax && ax < top)
        #expect(top.truncatingRemainder(dividingBy: 4) == 0)
    }
    @Test func peekHeightIsClampedAndSurvivesBadInsets() {
        #expect(AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: 500) == 56)
        #expect(AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: .nan) == 88)
        #expect(AreaSheetLowering.peekDetentHeight(accessibility: false, bottomSafeInset: -20) == 88)
    }

    @Test func peekSitsBelowTheSmallestFitStop() {
        // The fit stop's floor is 140 and in practice it is far taller (header plus
        // toolbar plus rows). On home-indicator phones the peek is under that floor.
        for ax in [false, true] {
            for inset: CGFloat in [20, 34] {
                #expect(AreaSheetLowering.peekDetentHeight(accessibility: ax, bottomSafeInset: inset) < 140)
            }
        }
    }

    @Test func hidingIsOnlyAllowedWhenNothingNeedsTheSheet() {
        #expect(AreaSheetLowering.canHide(isWide: false, isRecording: false, nestedPresentationActive: false))
        #expect(!AreaSheetLowering.canHide(isWide: false, isRecording: true, nestedPresentationActive: false))
        #expect(!AreaSheetLowering.canHide(isWide: false, isRecording: false, nestedPresentationActive: true))
        #expect(!AreaSheetLowering.canHide(isWide: true, isRecording: false, nestedPresentationActive: false))
    }

    @Test func swipeDismissIsHonoredOnlyFromThePeek() {
        #expect(AreaSheetLowering.acceptsSwipeDismiss(atPeek: true, canHide: true))
        #expect(!AreaSheetLowering.acceptsSwipeDismiss(atPeek: false, canHide: true))
        #expect(!AreaSheetLowering.acceptsSwipeDismiss(atPeek: true, canHide: false))
    }

    @Test func fitStopFollowsMeasurementsExceptFromThePeek() {
        #expect(AreaSheetLowering.repointsFitStop(atMinStop: true, atPeek: false))
        #expect(!AreaSheetLowering.repointsFitStop(atMinStop: true, atPeek: true))
        #expect(!AreaSheetLowering.repointsFitStop(atMinStop: false, atPeek: false))
    }

    @Test func recordingOrNestedPresentationRevealsAHiddenSheet() {
        #expect(AreaSheetLowering.mustReveal(isRecording: true, nestedPresentationActive: false))
        #expect(AreaSheetLowering.mustReveal(isRecording: false, nestedPresentationActive: true))
        #expect(!AreaSheetLowering.mustReveal(isRecording: false, nestedPresentationActive: false))
    }

    @Test func pickingATrailOnTheMapRaisesAPeekingOrHiddenSheet() {
        #expect(AreaSheetLowering.raisesForSelection(atPeek: true, hidden: false, isRecording: false))
        #expect(AreaSheetLowering.raisesForSelection(atPeek: false, hidden: true, isRecording: false))
        #expect(!AreaSheetLowering.raisesForSelection(atPeek: false, hidden: false, isRecording: false))
        #expect(!AreaSheetLowering.raisesForSelection(atPeek: true, hidden: false, isRecording: true))
    }
}
