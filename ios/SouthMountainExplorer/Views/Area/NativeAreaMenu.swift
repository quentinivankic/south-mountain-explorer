import SwiftUI

/// The native area menu: a stock `List` in a `NavigationStack`, with the area
/// name as the navigation title, stock `.searchable`, `Menu` filters,
/// `ContentUnavailableView` empty states and `ProgressView` coverage bars.
/// `AreaView` owns every piece of state and handler; this view only shows it.
struct NativeAreaMenu: View {
    let area: Area
    let areaName: String
    let isRecording: Bool
    let atPeek: Bool
    let completed: Int
    let summaryLine: String
    let filtered: [Trail]
    let hasActiveFilter: Bool
    let trackingToast: String?
    /// Safe-area trailing inset to keep controls out from under the status column.
    let trailingInset: CGFloat

    @Binding var selectedTrailId: String?
    @Binding var statusFilter: TrailStatusFilter
    @Binding var difficultyFilter: TrailDifficultyFilter
    @Binding var lengthFilter: TrailLengthFilter
    @Binding var routeFilter: TrailRouteFilter
    @Binding var sort: TrailSort
    @Binding var searchQuery: String
    @Binding var searchActive: Bool

    let onStartHike: () -> Void
    let onPlanHike: () -> Void
    let onCollection: () -> Void
    let onRecordTrail: (Trail) -> Void
    let onRecordingFinished: (FinishedRecording?) -> Void

    @Environment(RecordingService.self) private var recording
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @AppStorage(StorageKeys.units) private var units: UnitsPreference = .imperial

    private var selectedTrail: Trail? {
        selectedTrailId.flatMap { id in area.trails.first { $0.id == id } }
    }
    private var areaComplete: Bool {
        area.resolvedTrailCount > 0 && completed >= area.resolvedTrailCount
    }
    private var accessibilityLayout: Bool { dynamicTypeSize.isAccessibilitySize }
    private var activeFilterCount: Int {
        var n = 0
        if statusFilter != .all { n += 1 }
        if difficultyFilter != .all { n += 1 }
        if lengthFilter != .all { n += 1 }
        if routeFilter != .all { n += 1 }
        if !trimmedQuery.isEmpty { n += 1 }
        return n
    }
    private var trimmedQuery: String { searchQuery.trimmingCharacters(in: .whitespaces) }

    var body: some View {
        ScrollViewReader { proxy in
            List {
                if isRecording && !atPeek && accessibilityLayout {
                    RecordingPanel(area: area, onStop: onRecordingFinished)
                        .listRowInsets(EdgeInsets())
                        .listRowSeparator(.hidden)
                }
                if showsSummaryRows {
                    Section { summaryRows }
                }
                if !isRecording {
                    Section { actionButtons }
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                        .listRowInsets(EdgeInsets(top: 2, leading: 16, bottom: 6, trailing: 16))
                }
                Section {
                    if filtered.isEmpty {
                        emptyState
                            .listRowSeparator(.hidden)
                    } else {
                        ForEach(filtered) { trail in
                            NativeTrailRow(
                                trail: trail,
                                areaId: area.id,
                                areaParking: area.parking,
                                selectedTrailId: $selectedTrailId,
                                trailingInset: trailingInset,
                                onRecordTrail: onRecordTrail)
                                .id(trail.id)
                                .listRowInsets(EdgeInsets(top: 4, leading: 16, bottom: 4, trailing: 16))
                                .listRowBackground(
                                    trail.id == selectedTrailId ? Color.accentColor.opacity(0.15) : nil)
                        }
                    }
                } header: {
                    listHeader
                }
            }
            .listStyle(.plain)
            .accessibilityIdentifier("trail-list-scroll")
            .ignoresSafeArea(.container, edges: .trailing)
            .searchable(text: $searchQuery, isPresented: $searchActive,
                        placement: .navigationBarDrawer(displayMode: .always),
                        prompt: "Search trails")
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .safeAreaInset(edge: .top, spacing: 0) {
                if isRecording && !atPeek && !accessibilityLayout {
                    RecordingPanel(area: area, onStop: onRecordingFinished)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .overlay(alignment: .top) {
                if let toast = trackingToast {
                    Text(toast)
                        .font(.caption.weight(.medium))
                        .padding(.horizontal, 14)
                        .padding(.vertical, 7)
                        .background(.thinMaterial, in: Capsule())
                        .padding(.top, 6)
                        .transition(.opacity)
                        .allowsHitTesting(false)
                }
            }
            .onChange(of: selectedTrailId, initial: true) { _, id in
                guard let id else { return }
                withAnimation { proxy.scrollTo(id, anchor: .top) }
            }
        }
        .navigationTitle(areaName)
        .navigationBarTitleDisplayMode(.inline)
        .modifier(NativeSubtitle(text: summaryLine, recording: isRecording && atPeek))
        .toolbar {
            if isRecording && atPeek {
                ToolbarItem(placement: .principal) {
                    VStack(spacing: 0) {
                        Text(areaName).font(.headline).lineLimit(1)
                        peekRecordingLine
                    }
                }
            }
        }
    }

    // MARK: Summary

    /// iOS 26 and later show the summary as the navigation subtitle. Earlier
    /// versions, and accessibility sizes, show it as the first rows of the list.
    private var showsSummaryRows: Bool {
        if #available(iOS 26.0, *) { return accessibilityLayout }
        return true
    }

    @ViewBuilder
    private var summaryRows: some View {
        if accessibilityLayout {
            LabeledContent("Trails", value: "\(area.resolvedTrailCount)")
            LabeledContent("Total Distance",
                           value: UnitFormatter.distance(miles: area.resolvedTotalMi, units: units))
            LabeledContent("Completed") {
                Text("\(completed) of \(area.resolvedTrailCount)")
                    .foregroundStyle(areaComplete ? .green : .secondary)
            }
        } else {
            Text(summaryLine)
                .foregroundStyle(areaComplete ? .green : .secondary)
                .accessibilityIdentifier("area-header-title")
        }
    }

    private var peekRecordingLine: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let rec = recording.activeRecording
            let elapsed = rec.map { max(0, Int(context.date.timeIntervalSince($0.startedAt))) } ?? 0
            let time = elapsed >= 3600
                ? String(format: "%d:%02d:%02d", elapsed / 3600, (elapsed % 3600) / 60, elapsed % 60)
                : String(format: "%02d:%02d", elapsed / 60, elapsed % 60)
            let dist = UnitFormatter.distance(miles: rec?.distanceMi ?? 0, units: units)
            Text("Recording \u{00B7} \(time) \u{00B7} \(dist)")
                .font(.subheadline.weight(.semibold).monospacedDigit())
                .foregroundStyle(.red)
                .lineLimit(1)
                .accessibilityLabel("Recording, \(time) elapsed, \(dist)")
                .accessibilityIdentifier("area-peek-recording-line")
        }
    }

    // MARK: Actions
    /// One compact row: Start a Hike is the primary button, Plan a Hike and
    /// Collection are secondary. When the full titles do not fit the row uses
    /// short titles; at large text sizes it becomes a stack.
    @ViewBuilder
    private var actionButtons: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { actionButton(.record, short: false, icon: false)
                actionButton(.plan, short: false, icon: false)
                actionButton(.collection, short: false, icon: false) }
            HStack(spacing: 8) { actionButton(.record, short: true, icon: false)
                actionButton(.plan, short: true, icon: false)
                actionButton(.collection, short: true, icon: false) }
            VStack(spacing: 8) { actionButton(.record, short: false, icon: true)
                actionButton(.plan, short: false, icon: true)
                actionButton(.collection, short: false, icon: true) }
        }
        .controlSize(.regular)
        .lineLimit(1)
        .padding(.trailing, trailingInset)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("area-action-group")
    }

    private enum ActionKind { case record, plan, collection }

    @ViewBuilder
    private func actionButton(_ kind: ActionKind, short: Bool, icon: Bool) -> some View {
        let selected = selectedTrail
        switch kind {
        case .record:
            let title = selected == nil ? (short ? "Start" : "Start a Hike") : (short ? "Record" : "Record This Trail")
            Button(action: onStartHike) {
                label(title, "record.circle", icon)
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("area-record-button")
            .accessibilityLabel(selected.map { "Record \($0.name)" } ?? "Start a hike")
        case .plan:
            Button(action: onPlanHike) {
                label(short ? "Plan" : "Plan a Hike",
                      "point.topleft.down.to.point.bottomright.curvepath", icon)
            }
            .buttonStyle(.bordered)
            .accessibilityIdentifier("area-plan-button")
            .accessibilityLabel("Plan a hike")
            .accessibilityHint("Finds a hike that fits your time.")
        case .collection:
            Button(action: onCollection) {
                label("Collection", "trophy", icon)
            }
            .buttonStyle(.bordered)
            .accessibilityIdentifier("area-collection-button")
            .accessibilityLabel("Collection \u{2014} badges earned in this area")
        }
    }

    @ViewBuilder
    private func label(_ title: String, _ symbol: String, _ icon: Bool) -> some View {
        if icon {
            Label(title, systemImage: symbol).frame(maxWidth: .infinity)
        } else {
            Text(title).frame(maxWidth: .infinity)
        }
    }

    // MARK: List header, filters, empty states

    private var listHeader: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text("Trails")
                    .font(.headline)
                    .foregroundStyle(.primary)
                Spacer()
                NativeTrailFilterMenu(
                    statusFilter: $statusFilter, difficultyFilter: $difficultyFilter,
                    lengthFilter: $lengthFilter, routeFilter: $routeFilter, sort: $sort,
                    activeCount: activeFilterCount, onClearAll: clearFilters)
                    .padding(.trailing, trailingInset)
            }
            if activeFilterCount > 0 {
                HStack(spacing: 8) {
                    Text("Showing \(filtered.count) of \(area.trails.count)")
                    Button("Clear") { clearFilters(includingSearch: true) }
                        .buttonStyle(.borderless)
                    Spacer(minLength: 0)
                }
                .font(.caption)
                .foregroundStyle(.secondary)
            }
        }
        .textCase(nil)
    }

    private func clearFilters() { clearFilters(includingSearch: false) }

    private func clearFilters(includingSearch: Bool) {
        statusFilter = .all
        difficultyFilter = .all
        lengthFilter = .all
        routeFilter = .all
        if includingSearch { searchQuery = "" }
    }

    @ViewBuilder
    private var emptyState: some View {
        if activeFilterCount > 0 {
            if !trimmedQuery.isEmpty && activeFilterCount == 1 {
                ContentUnavailableView.search(text: trimmedQuery)
            } else {
                ContentUnavailableView {
                    Label("No trails match these filters.",
                          systemImage: "line.3.horizontal.decrease.circle")
                } actions: {
                    Button("Clear filters") { clearFilters(includingSearch: true) }
                }
            }
        } else {
            ContentUnavailableView {
                Label("Trail data didn't load.", systemImage: "exclamationmark.triangle")
            } description: {
                Text("Try closing and reopening this area, or use Settings \u{2192} Refresh Trail Data.")
            }
        }
    }
}

/// Subtitle under the navigation title on iOS 26 and later. Hidden while the
/// peek shows the recording line in the title area instead.
private struct NativeSubtitle: ViewModifier {
    let text: String
    let recording: Bool
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.navigationSubtitle(recording ? "" : text)
        } else {
            content
        }
    }
}

/// Filters and sort as nested stock menus of pickers.
struct NativeTrailFilterMenu: View {
    @Binding var statusFilter: TrailStatusFilter
    @Binding var difficultyFilter: TrailDifficultyFilter
    @Binding var lengthFilter: TrailLengthFilter
    @Binding var routeFilter: TrailRouteFilter
    @Binding var sort: TrailSort
    let activeCount: Int
    let onClearAll: () -> Void

    var body: some View {
        Menu {
            Menu {
                Picker("Status", selection: $statusFilter) {
                    ForEach(TrailStatusFilter.allCases) { Text($0.label).tag($0) }
                }
            } label: {
                Label("Status: \(statusFilter.label)", systemImage: "checkmark.circle")
            }
            Menu {
                Picker("Difficulty", selection: $difficultyFilter) {
                    ForEach(TrailDifficultyFilter.allCases) { Text($0.label).tag($0) }
                }
            } label: {
                Label("Difficulty: \(difficultyFilter.label)", systemImage: "figure.hiking")
            }
            Menu {
                Picker("Length", selection: $lengthFilter) {
                    ForEach(TrailLengthFilter.allCases) { Text($0.label).tag($0) }
                }
            } label: {
                Label("Length: \(lengthFilter.label)", systemImage: "ruler")
            }
            Menu {
                Picker("Route", selection: $routeFilter) {
                    ForEach(TrailRouteFilter.allCases) { Text($0.label).tag($0) }
                }
            } label: {
                Label("Route: \(routeFilter.label)", systemImage: "arrow.triangle.2.circlepath")
            }
            Divider()
            Menu {
                Picker("Sort", selection: $sort) {
                    ForEach(TrailSort.allCases) { s in
                        Label(s.label, systemImage: s.systemImage).tag(s)
                    }
                }
            } label: {
                Label("Sort: \(sort.label)", systemImage: "arrow.up.arrow.down")
            }
            if activeCount > 0 {
                Divider()
                Button(role: .destructive, action: onClearAll) {
                    Label("Clear All", systemImage: "xmark.circle")
                }
            }
        } label: {
            Label(activeCount > 0 ? "\(activeCount)" : "Filter",
                  systemImage: activeCount > 0
                    ? "line.3.horizontal.decrease.circle.fill"
                    : "line.3.horizontal.decrease.circle")
                .labelStyle(.titleAndIcon)
                .font(.subheadline)
        }
        .menuStyle(.button)
        .buttonStyle(.bordered)
        .accessibilityLabel("Filter trails")
        .accessibilityIdentifier("trail-filter-button")
    }
}
