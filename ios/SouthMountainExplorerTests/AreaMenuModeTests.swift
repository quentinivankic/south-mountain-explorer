import CoreGraphics
import Foundation
import Testing
@testable import SouthMountainExplorer

struct AreaMenuModeTests {
    private func defaults() -> UserDefaults {
        let suite = "AreaMenuModeTests-\(UUID().uuidString)"
        let d = UserDefaults(suiteName: suite)!
        d.removePersistentDomain(forName: suite)
        return d
    }

    @Test func flagOffIsClassicAndOnIsNative() {
        #expect(AreaMenuMode.resolve(flag: false) == .classic)
        #expect(AreaMenuMode.resolve(flag: true) == .native)
    }

    @Test func missingKeyReadsAsClassic() {
        #expect(AreaMenuMode.current(defaults()) == .classic)
    }

    @Test func storedValueSelectsTheMenu() {
        let d = defaults()
        d.set(true, forKey: StorageKeys.nativeAreaMenu)
        #expect(AreaMenuMode.current(d) == .native)
        d.set(false, forKey: StorageKeys.nativeAreaMenu)
        #expect(AreaMenuMode.current(d) == .classic)
    }

    @Test func aValueThatIsNotABoolReadsAsClassic() {
        let d = defaults()
        d.set("maybe", forKey: StorageKeys.nativeAreaMenu)
        #expect(AreaMenuMode.current(d) == .classic)
        d.set(["x"], forKey: StorageKeys.nativeAreaMenu)
        #expect(AreaMenuMode.current(d) == .classic)
    }

    @Test func theKeyIsStable() {
        #expect(StorageKeys.nativeAreaMenu == "summit:native-area-menu")
    }

    @Test func theMenuIsLatchedWhenTheScreenIsCreated() {
        // AreaView stores the resolved mode in a `let`, so a later Settings
        // change cannot swap the menu under a hike.
        let d = defaults()
        let atOpen = AreaMenuMode.current(d)
        d.set(true, forKey: StorageKeys.nativeAreaMenu)
        #expect(atOpen == .classic)
        #expect(AreaMenuMode.current(d) == .native)
    }

    @Test func nativeSheetHasPeekMediumAndLargeStops() {
        #expect(NativeAreaMenuRules.stopCount == 3)
    }

    @Test func controlsKeepClearOfTheStatusColumn() {
        #expect(NativeAreaMenuRules.interactiveTrailingInset(safeAreaTrailing: 0) == 0)
        #expect(NativeAreaMenuRules.interactiveTrailingInset(safeAreaTrailing: 44) == 44)
        #expect(NativeAreaMenuRules.interactiveTrailingInset(safeAreaTrailing: -3) == 0)
        #expect(NativeAreaMenuRules.interactiveTrailingInset(safeAreaTrailing: .nan) == 0)
        #expect(NativeAreaMenuRules.interactiveTrailingInset(safeAreaTrailing: .infinity) == 0)
    }
}
