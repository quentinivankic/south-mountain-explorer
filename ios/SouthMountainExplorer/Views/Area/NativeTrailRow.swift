import SwiftUI

/// One trail in the native area menu. Stock `Button`s, `Label`s and
/// `ProgressView`. Tapping the row selects the trail on the map and expands its
/// detail in place; the trailing button marks it complete, or records it once
/// the row is selected. Same behavior as `TrailRow`, same accessibility names.
struct NativeTrailRow: View {
    let trail: Trail
    let areaId: String
    var areaParking: [ParkingLot]? = nil
    @Binding var selectedTrailId: String?
    /// Space kept free at the trailing edge so no control sits under the
    /// folded Duo's status column.
    var trailingInset: CGFloat = 0
    var onRecordTrail: ((Trail) -> Void)? = nil

    @Environment(ProgressService.self) private var progress
    @Environment(CoverageService.self) private var coverage
    @Environment(RecordingService.self) private var recording
    @Environment(LocationService.self) private var location
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @AppStorage(StorageKeys.units) private var units: UnitsPreference = .imperial

    /// Chart direction, latched when the detail opens so it does not mirror
    /// mid-hike. See `TrailRow.profileStartIsNearer`.
    @State private var profileStartIsNearer = true

    private var isComplete: Bool { progress.isComplete(trail, areaId: areaId) }
    private var coveragePct: Double { coverage.trailCoverage(areaId: areaId, trailId: trail.id) }
    private var isRecordingThis: Bool { recording.activeRecording?.trailId == trail.id }
    private var isSelected: Bool { selectedTrailId == trail.id }
    private var accessibilityLayout: Bool { dynamicTypeSize.isAccessibilitySize }

    private var difficultyColor: Color {
        switch trail.difficulty {
        case .easy: return .green
        case .moderate: return .orange
        case .hard: return .red
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                selectButton
                if !accessibilityLayout { secondaryButton }
            }
            if accessibilityLayout { secondaryButton }
            if isSelected { detail }
        }
        .padding(.trailing, trailingInset)
        .onChange(of: isSelected, initial: true) { _, nowSelected in
            guard nowSelected else { return }
            if let saved = ProfileDirectionStore.override(trailId: trail.id) {
                profileStartIsNearer = saved
            } else if let byParking = startIsNearerParking {
                profileStartIsNearer = byParking
            } else if let nearer = startIsNearerNow {
                profileStartIsNearer = nearer
            }
        }
    }

    // MARK: Header

    private var selectButton: some View {
        Button(action: toggleSelection) {
            HStack(alignment: .top, spacing: 12) {
                TrailShapeThumb(trail: trail, color: isComplete ? .completedTrail : difficultyColor)
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(trail.name)
                            .font(.body)
                            .fontWeight(isRecordingThis ? .semibold : .regular)
                            .foregroundStyle(.primary)
                        if isRecordingThis {
                            Image(systemName: "record.circle.fill")
                                .foregroundStyle(.red)
                                .symbolEffect(.pulse)
                        }
                    }
                    metadata
                    if coveragePct > 0.02 && !isComplete {
                        ProgressView(value: coveragePct)
                            .tint(difficultyColor)
                            .frame(maxWidth: accessibilityLayout ? .infinity : 120)
                    }
                }
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("trail-select-\(trail.id)")
        .accessibilityLabel(
            isSelected ? "Deselect Trail, \(trail.name)" : "Select Trail, \(trail.name)")
        .accessibilityHint(isSelected
            ? "Removes this trail from the map selection"
            : "Highlights this trail on the map and shows its details")
    }

    @ViewBuilder
    private var metadata: some View {
        let layout = accessibilityLayout
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4))
            : AnyLayout(HStackLayout(spacing: 8))
        layout {
            Label(UnitFormatter.distance(miles: trail.distanceMi, units: units),
                  systemImage: "figure.walk")
            if let gain = trail.gainFt, gain > 0 {
                Label(UnitFormatter.elevation(feet: Double(gain), units: units),
                      systemImage: "arrow.up.and.down")
                    .accessibilityLabel(
                        "\(UnitFormatter.elevation(feet: Double(gain), units: units)) of elevation change")
            }
            Text(trail.difficulty.rawValue)
                .foregroundStyle(difficultyColor)
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .accessibilityIdentifier("trail-metadata-\(trail.id)")
    }

    private var secondaryButton: some View {
        Button(action: performSecondaryAction) {
            if accessibilityLayout {
                Label(secondaryTitle, systemImage: secondarySymbol)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            } else {
                Image(systemName: secondarySymbol)
                    .font(.title3)
                    .symbolEffect(.pulse, isActive: isRecordingThis)
                    .frame(width: 44, height: 44)
            }
        }
        .buttonStyle(.borderless)
        .tint(secondaryTint)
        .accessibilityIdentifier("trail-secondary-\(trail.id)")
        .accessibilityLabel(secondaryLabel)
        .accessibilityHint(secondaryHint)
    }

    private var secondarySymbol: String {
        if isRecordingThis { return "record.circle.fill" }
        if isSelected { return "record.circle" }
        return isComplete ? "checkmark.circle.fill" : "checkmark.circle"
    }

    private var secondaryTint: Color {
        if isRecordingThis { return .red }
        if isSelected { return .accentColor }
        return isComplete ? .cyan : .secondary
    }

    private var secondaryTitle: String {
        if isSelected { return "Record Trail" }
        return isComplete ? "Mark Incomplete" : "Mark Complete"
    }

    private var secondaryLabel: String {
        if isSelected { return "Record Trail, \(trail.name)" }
        return isComplete ? "Mark Trail Incomplete, \(trail.name)" : "Mark Trail Complete, \(trail.name)"
    }

    private var secondaryHint: String {
        if isSelected { return "Starts recording this selected trail" }
        return isComplete ? "Removes this trail from completed trails" : "Adds this trail to completed trails"
    }

    private func performSecondaryAction() {
        if isSelected {
            onRecordTrail?(trail)
        } else {
            Task { await progress.toggleTrail(areaId: areaId, trailId: trail.id) }
        }
    }

    private func toggleSelection() {
        ActivityLogService.shared.log(
            category: "trail", action: "tap",
            context: ["areaId": areaId, "trailId": trail.id])
        withAnimation {
            selectedTrailId = isSelected ? nil : trail.id
        }
    }

    // MARK: Selected detail

    @ViewBuilder
    private var detail: some View {
        if let profile = trail.profileFt, profile.count >= 2 {
            TrailElevationProfileView(
                profileFt: profile,
                totalDistanceMi: trail.distanceMi,
                position: snappedFraction,
                startIsNearer: profileStartIsNearer,
                startEndLabel: TrailProfile.startEndCompassLabel(
                    segments: trail.segments, startIsNearer: profileStartIsNearer),
                profileGaps: trail.profileGaps ?? [],
                onFlip: {
                    let flipped = !profileStartIsNearer
                    profileStartIsNearer = flipped
                    ProfileDirectionStore.set(flipped, trailId: trail.id)
                    ActivityLogService.shared.log(
                        category: "trail", action: "profile-flip",
                        context: ["areaId": areaId, "trailId": trail.id,
                                  "startIsNearer": String(flipped)])
                }
            )
            .frame(
                minHeight: accessibilityLayout ? nil : 96,
                idealHeight: accessibilityLayout ? nil : 96,
                maxHeight: accessibilityLayout ? nil : 96,
                alignment: .top)
            .fixedSize(horizontal: false, vertical: accessibilityLayout)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("trail-profile-\(trail.id)")
            .accessibilityLabel(profileAccessibilityLabel)
        }
        if let pk = nearestParkingInfo {
            Label {
                Text(pk.text).foregroundStyle(.secondary)
            } icon: {
                Image(systemName: pk.isNear ? "p.circle.fill" : "figure.walk.circle")
                    .foregroundStyle(pk.isNear ? Color.blue : Color.orange)
            }
            .font(accessibilityLayout ? .body : .caption)
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("selected-trail-parking-detail")
            .accessibilityLabel(pk.text)
        }
    }

    private var nearestParkingInfo: (text: String, isNear: Bool)? {
        let pk = Area.nearestParkingWithFallback(
            lots: ParkingPoolService.shared.merged(with: areaParking, for: trail),
            for: trail)
        guard let top = pk.first else { return nil }
        if top.isNear { return ("Parking at the trailhead", true) }
        let dist = UnitFormatter.distance(meters: top.meters, units: units)
        let name = top.lot.name.map { "\($0), " } ?? ""
        return ("Nearest parking: \(name)\(dist) away", false)
    }

    private static let onTrailMeters = 50.0

    private var snappedFraction: Double? {
        guard isSelected, trail.profileFt != nil,
              let here = location.liveLocation ?? location.userLocation,
              let snap = TrailProfile.snap(lat: here.latitude, lon: here.longitude,
                                           segments: trail.segments),
              snap.offTrailMeters <= Self.onTrailMeters
        else { return nil }
        return snap.fraction
    }

    private var startIsNearerParking: Bool? {
        TrailProfile.startIsNearerParking(
            segments: trail.segments,
            lots: ParkingPoolService.shared.merged(with: areaParking, for: trail))
    }

    private var startIsNearerNow: Bool? {
        guard let here = location.liveLocation ?? location.userLocation else { return nil }
        return TrailProfile.startIsNearer(lat: here.latitude, lon: here.longitude,
                                          segments: trail.segments)
    }

    private var profileAccessibilityLabel: String {
        guard let profile = trail.profileFt, let lo = profile.min(), let hi = profile.max()
        else { return "Elevation profile" }
        let range = "Elevation profile, "
            + UnitFormatter.elevation(feet: Double(lo), units: units)
            + " to " + UnitFormatter.elevation(feet: Double(hi), units: units)
        guard let f = snappedFraction,
              let here = TrailProfile.elevationFt(profile, at: f)
        else { return range }
        return range + ", you are at "
            + UnitFormatter.elevation(feet: here, units: units)
            + ", \(Int((f * 100).rounded())) percent along"
    }
}
