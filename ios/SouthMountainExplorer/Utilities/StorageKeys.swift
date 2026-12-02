import Foundation

/// All `@AppStorage` / `UserDefaults` keys used by the app, in one
/// place so the strings don't drift across services and the Reset
/// All Progress action can't quietly leave anything behind.
enum StorageKeys {
    // MARK: - App preferences (theme/units/debugHUD never cleared;
    //         onboarded IS cleared by Reset All Progress so the
    //         new-user-experience test cycle works)

    static let onboarded = "summit:onboarded"
    static let theme = "summit:theme"

    /// Developer-facing debug HUD toggle. When true, TrailMapView
    /// overlays a translucent box showing FPS, MKMapView overlay
    /// count, last `updateUIView` duration, and resident memory.
    /// Off by default; flipped from Settings → Developer.
    static let debugHUD = "summit:debug-hud"

    /// Map style for `MapKitMapView`. Raw value matches
    /// `MapStylePreference` enum (`standard` / `satellite` / `hybrid`).
    /// Default `standard` — same as the prior hardcoded `mv.mapType`.
    static let mapStyle = "summit:map-style"
    /// Share (0.3-0.7) of the usable width the area screen's side panel takes
    /// on wide windows (unfolded Duo). Unset/0 means "use the default".
    static let areaPanelFraction = "summit:area-panel-fraction"
    /// Show the faint Tonto trail-mesh backdrop behind the main tabs. Default on.
    static let trailMesh = "summit:trail-mesh"
    /// Beta: use the native SwiftUI area menu instead of the classic one.
    /// Default off. Read once when an area opens (see `AreaMenuMode`).
    static let nativeAreaMenu = "summit:native-area-menu"

    /// Distance + elevation unit preference. Raw value matches
    /// `UnitsPreference` (`imperial` / `metric`). Default `imperial`
    /// (Arizona dev). Affects every distance / elevation display
    /// site via `UnitFormatter`.
    static let units = "summit:units"
    /// Turn cues: spoken guidance and haptics. Both default ON; an unset key
    /// means on (read through `TurnCueDispatcher.boolSetting`). Preferences,
    /// so Reset All Progress leaves them alone.
    static let turnCueVoice = "summit:turn-cue-voice"
    static let turnCueHaptics = "summit:turn-cue-haptics"
    /// Turn cues as local notifications while the app is not active. Default OFF
    /// (unlike voice/haptics): read with `defaults.bool(forKey:)`.
    static let turnCueNotifyLocked = "summit:turn-cue-notify-locked"

    // MARK: - User progress (cleared by Reset All Progress)

    static let completedTrails = "summit:completed"
    /// Geometry fingerprints of completed trails, so completion follows the
    /// physical trail across duplicate areas. Backfilled from `completedTrails`;
    /// cleared alongside it on Reset All Progress.
    static let completedTrailFingerprints = "summit:completed-fingerprints"
    static let coverage = "summit:coverage"
    /// Per-trail coverage *since the last completion* — resets to 0
    /// when a trail completes, then climbs as the user re-walks it.
    /// Drives the "X% remaining" copy and the map's walked-since-
    /// completion overlay. Parallel to `coverage` (lifetime); both
    /// are needed because lifetime stays pinned near 1.0 after a
    /// completion and can't represent "how much you've walked of
    /// the upcoming completion cycle."
    static let coverageSinceCompletion = "summit:coverage-since-completion"
    static let favorites = "summit:favorites"
    static let activeRecording = "summit:active-recording"
    static let userLocationLat = "location.lat"
    static let userLocationLon = "location.lon"

    // MARK: - Telemetry (kept across resets)

    static let areaOpenedAt = "summit:area-opened-at"
    static let appSessions = "summit:app-sessions"

    /// Set once the user joins the out-of-region waitlist, so the
    /// Explore prompt flips to a compact "you're on the list" state
    /// instead of asking again. Not progress → not cleared by Reset.
    static let waitlistJoined = "summit:waitlist-joined"

    /// Count of tips the user has left via the (optional) tip jar.
    /// TrekDex is free; tips are a pure thank-you with no unlock, so
    /// this only drives the "you're a supporter ♥" acknowledgment.
    /// Kept across resets — it's not hike progress.
    static let tipsGiven = "summit:tips-given"

    /// Per-trail OVERRIDE of the elevation profile's direction, as
    /// `[trailId: startIsNearer]`. Empty by default: the profile orients
    /// itself by whichever trail END is nearest you, and this only records
    /// the trails where you said otherwise.
    ///
    /// The override exists because the automatic answer is weakest exactly
    /// where you're most likely to be looking — browsing from home, "nearest
    /// end" is near-arbitrary and nothing on screen tells you which way it
    /// went. CLAUDE.md pre-registered this remedy ("complaints that browsed
    /// profiles read backwards → add the pin/flip override, don't swap the
    /// default"), so the latched-nearest-end default is unchanged and this
    /// sits on top of it.
    ///
    /// Survives Reset All Progress: it's a display preference, not hike data.
    static let profileDirectionOverrides = "summit:profile-direction-overrides"

    /// Show EVERY parking lot in an area, instead of only the selected trail's
    /// nearest few. Default false — the selected-trail gate (#429) is the right
    /// default and keeps a busy map readable.
    ///
    /// The toggle exists because that gate makes an area's parking
    /// undiscoverable. Measured on helena-lewis-and-clark-national-forest-mt:
    /// 31 lots exist, but only 38 of 233 trails (16%) have one within the 805 m
    /// endpoint radius, and the MEDIAN trail's nearest lot is 5.7 miles away. So
    /// clicking through trails shows nothing and reads as "this forest has no
    /// parking" when it has 31 lots.
    ///
    /// Deliberately NOT solved by widening the radius: a lot 5.7 mi from a
    /// trail's end is not that trail's parking, and admitting it would revive
    /// the across-the-road false-association the containment gate fixed, at
    /// forest scale. Per-trail stays strict; this shows the area's parking as
    /// its own answer.
    static let showAllParking = "summit:show-all-parking"

    // MARK: - Internal caches (cleared by their own paths,
    //         e.g. Clear All Downloads also clears the prefetch cooldown)

    static let prefetchNearbyLastLat = "prefetch.nearby.lastLat"
    static let prefetchNearbyLastLon = "prefetch.nearby.lastLon"
    /// Settings > Offline Trails > Download by State: allow cellular data.
    /// Default false. Not reset by Reset All Progress (a preference).
    static let offlineStatesAllowCellular = "offline.states.allowCellular"
    /// Area ids the user downloaded via the per-area flows. State Remove
    /// never deletes these. Cleared together with the offline ledger.
    static let offlineStatesUserHeld = "offline.states.userHeld"

    // MARK: - One-time migrations

    /// Schema version for `hike-history.json` classification fields
    /// (`completedTrailIds` vs `revisitedTrailIds`). v1 backfills the
    /// shuffle introduced by the pre-build-6 mergeCoverage bug. Bump
    /// if a future migration touches the same fields.
    static let hikeHistoryMigrationVersion = "summit:history-migration-version"

    /// Exact tombstone for the one preference owned by the retired automatic
    /// diagnostics uploader. Do not broaden this into a namespace sweep: future
    /// developer preferences must survive this migration.
    private static let retiredDebugDiagAutoSyncKey = "summit:debug-diag-autosync"

    static func removeRetiredDebugDiagAutoSyncPreference(
        from defaults: UserDefaults = .standard
    ) {
        defaults.removeObject(forKey: retiredDebugDiagAutoSyncKey)
    }

    /// Keys wiped by the "Reset All Progress" action in Settings.
    /// Theme, units, telemetry, and prefetch cooldowns stay
    /// untouched — see comments above. Onboarding IS cleared so the
    /// new-user-experience test cycle (Export → Reset → poke around
    /// fresh state → Import) actually exercises the onboarding flow
    /// — otherwise the post-reset app skips straight past it.
    static let resetAllKeys: [String] = [
        onboarded,
        completedTrails,
        coverage,
        coverageSinceCompletion,
        favorites,
        activeRecording,
        userLocationLat,
        userLocationLon,
    ]
}
