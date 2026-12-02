import Foundation
import CoreGraphics
import SwiftUI

/// Which area menu the area screen builds. The classic menu is the default.
/// The native menu is a beta, chosen in Settings, and applies the next time an
/// area opens: `AreaView` reads it once when it is created, so the menu never
/// swaps while a hike is being recorded.
enum AreaMenuMode: Equatable {
    case classic
    case native

    static func resolve(flag: Bool) -> AreaMenuMode { flag ? .native : .classic }

    /// A missing key reads as off. A launch argument (`-summit:native-area-menu YES`)
    /// arrives as text, which `bool(forKey:)` also reads as on.
    static func current(_ defaults: UserDefaults = .standard) -> AreaMenuMode {
        resolve(flag: defaults.bool(forKey: StorageKeys.nativeAreaMenu))
    }
}

/// Pure rules for the native area menu.
enum NativeAreaMenuRules {
    /// The three stops of the native sheet: the peek, then medium and large.
    /// Medium and large are the stock detents.
    static let stopCount = 3

    /// Trailing inset for controls a finger can press. On the folded Duo the
    /// list draws under the right-hand status column, but nothing tappable may
    /// sit there. Zero or an invalid inset means no extra space.
    static func interactiveTrailingInset(safeAreaTrailing: CGFloat) -> CGFloat {
        guard safeAreaTrailing.isFinite, safeAreaTrailing > 0 else { return 0 }
        return safeAreaTrailing
    }
}
