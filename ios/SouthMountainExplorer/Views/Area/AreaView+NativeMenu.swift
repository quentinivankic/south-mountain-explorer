import SwiftUI

/// The native area menu (beta). Everything here only reads `AreaView`'s state
/// and calls its existing handlers; the map, planner, recording and data model
/// are untouched. Chosen in Settings, applied the next time an area opens.
extension AreaView {

    // MARK: Sheet

    /// Presented once the area has loaded and the loading floor has passed.
    /// A swipe down from the peek hides the sheet, only when hiding is allowed.
    var nativeSheetPresented: Binding<Bool> {
        Binding(
            get: {
                self.useNativeMenu && self.area != nil && self.minLoadingTimeElapsed
                    && !self.isWideLayout && !self.sheetHidden
            },
            set: { newValue in
                if !newValue, AreaSheetLowering.acceptsSwipeDismiss(
                    atPeek: self.atPeek || self.nativeSkipsPeek, canHide: self.canHideSheet) {
                    self.sheetHidden = true
                }
            }
        )
    }

    /// With a trailing rail (the folded Duo) a peek bar would sit over the rail
    /// and the Apple Maps mark, so lowering goes straight to hidden. While
    /// recording the sheet cannot hide, so the peek stays (known overlap).
    var nativeSkipsPeek: Bool { measuredTrailingInset > 0 && !isRecording }
    var nativeDetentSet: [PresentationDetent] {
        nativeSkipsPeek ? [NativeAreaMenuRules.defaultDetent, .large]
            : [peekDetent, NativeAreaMenuRules.defaultDetent, .large]
    }
    /// The sheet over the map: stock detents, stock drag indicator, default
    /// background, and the map stays interactive at every stop.
    func nativeSheet(area: Area) -> some View {
        nativeMenuRoot(area: area)
            .onGeometryChange(for: CGFloat.self) { proxy in
                WindowMetrics.size.height - proxy.frame(in: .global).minY
            } action: { top in
                if abs((measuredSheetTop ?? -1) - top) >= 1 { measuredSheetTop = top }
            }
            .presentationDetents(Set(nativeDetentSet), selection: $nativeDetent)
            .presentationDragIndicator(.visible)
            .presentationBackgroundInteraction(.enabled)
            .presentationContentInteraction(.scrolls)
            .interactiveDismissDisabled(
                !AreaSheetLowering.acceptsSwipeDismiss(
                    atPeek: atPeek || nativeSkipsPeek, canHide: canHideSheet))
            .onChange(of: nativeSkipsPeek) { _, skips in
                if skips, atPeek { nativeDetent = NativeAreaMenuRules.defaultDetent }
            }
            .onChange(of: nativeDetent, initial: true) { old, detent in
                atPeek = detent == peekDetent
                guard old != detent else { return }
                // The visible map changed size: re-frame a selected trail.
                if selectedTrailId != nil, !isRecording { scheduleSelectedTrailRefit() }
            }
            // A rotation or text size change moves the peek height; follow it
            // only when the user is parked there.
            .onChange(of: peekHeight) { _, _ in
                if atPeek { nativeDetent = peekDetent }
            }
            .onDisappear { selectedTrailRefit?.cancel() }
    }

    /// The menu itself: a `NavigationStack` around the list, with every nested
    /// sheet, alert and dialog attached to it (one presentation per ancestor).
    func nativeMenuRoot(area: Area) -> some View {
        let completed = progress.completionCount(in: area.id, trails: area.trails)
        return nativePresentations(
            NavigationStack {
                NativeAreaMenu(
                    area: area,
                    areaName: areaName,
                    isRecording: isRecording,
                    atPeek: atPeek && !isWideLayout,
                    completed: completed,
                    summaryLine: areaSummaryLine(area: area, completed: completed),
                    filtered: filtered,
                    hasActiveFilter: hasActiveFilter,
                    trackingToast: trackingModeToast,
                    trailingInset: NativeAreaMenuRules.interactiveTrailingInset(
                        safeAreaTrailing: measuredTrailingInset),
                    selectedTrailId: $selectedTrailId,
                    statusFilter: $statusFilter,
                    difficultyFilter: $difficultyFilter,
                    lengthFilter: $lengthFilter,
                    routeFilter: $routeFilter,
                    sort: $trailSort,
                    searchQuery: $trailSearchQuery,
                    searchActive: $nativeSearchActive,
                    onStartHike: { tryStartRecording(trailId: selectedTrailId) },
                    onPlanHike: { showPlanHike = true },
                    onCollection: { showCollection = true },
                    onRecordTrail: { trail in tryStartRecording(trailId: trail.id) },
                    onRecordingFinished: { finished in
                        finishedRecording = finished
                        showSummary = finished != nil
                        Task { await loadPastPaths() }
                    }
                )
            },
            area: area)
    }

    // MARK: Controls over the map

    var nativeMapControlCluster: some View {
        let selected = selectedTrailId.flatMap { id in area?.trails.first { $0.id == id } }
        return NativeMapControls(
            areaId: areaId,
            area: area,
            selectedTrail: selected,
            mapStyle: $mapStyle,
            showAllParking: $showAllParking,
            isFavorite: favorites.isFavorite(areaId),
            trackingMode: trackingMode,
            onCycleTracking: {
                if !location.isAuthorized { location.requestPermission(); return }
                trackingMode = trackingMode.next
                showTrackingModeToast(trackingMode.toastLabel)
            },
            onRecenter: {
                if !location.isAuthorized { location.requestPermission(); return }
                recenterTick &+= 1
            },
            onClose: {
                ActivityLogService.shared.log(
                    category: "area", action: "closed", context: ["areaId": areaId])
                dismiss()
            },
            onToggleFavorite: { Task { await favorites.toggle(areaId: areaId) } },
            onExportTrail: { exportTrailGpx($0) },
            onExportArea: { exportAreaGpx() },
            onReport: { reportingTrail = $0 }
        )
        .onGeometryChange(for: CGFloat.self) { proxy in
            proxy.frame(in: .global).maxY
        } action: { bottom in
            if bottom.isFinite, abs(measuredMapControlsBottom - bottom) >= 1 {
                measuredMapControlsBottom = bottom
            }
        }
    }

    /// Way back once the sheet is hidden.
    @ViewBuilder
    var nativeShowListButton: some View {
        if sheetHidden, !isWideLayout {
            Button {
                withAnimation { revealSheet() }
            } label: {
                Label("Show list", systemImage: "list.bullet")
            }
            .modifier(NativeFloatingProminentStyle())
            .controlSize(.large)
            .padding(.bottom, 12)
            .accessibilityLabel("Show trail list")
            .accessibilityIdentifier("area-show-list-button")
            .transition(.opacity)
        }
    }

    // MARK: Nested presentations

    /// The same sheets, alerts and dialogs as the classic menu, with the same
    /// text and handlers. They attach to the menu root so they present over it.
    @ViewBuilder
    func nativePresentations<Content: View>(_ content: Content, area: Area) -> some View {
        content
            .sheet(item: $areaGpxShareURL) { wrapped in
                ShareSheet(items: [wrapped.url])
            }
            .exportFailureAlert($exportFailure)
            .sheet(item: $reportingTrail) { trail in
                ReportTrailView(trail: trail, areaId: areaId, areaName: areaName)
            }
            .sheet(isPresented: $showSummary) {
                if let finished = finishedRecording {
                    RecordingSummarySheet(finished: finished, areaName: areaName, trails: area.trails)
                }
            }
            .sheet(isPresented: $showAreaComplete) {
                AreaCompletionView(area: area)
                    .presentationDetents([.large])
            }
            .sheet(isPresented: $showCollection) {
                NavigationStack {
                    DexView(area: area)
                        .navigationTitle("Collection")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .topBarTrailing) {
                                Button("Done") { showCollection = false }
                            }
                        }
                }
                .presentationDetents([.large])
                .onAppear {
                    AnalyticsService.shared.capture(.dexOpened(areaId: area.id))
                }
            }
            .sheet(isPresented: $showPlanHike) {
                PlanHikeSheet(
                    area: area,
                    controller: planHike,
                    onDropPin: { target in beginPlanPick(target) },
                    onStartHike: { startPlannedHike() },
                    onClose: { showPlanHike = false },
                    isCollapsed: planHike.preview.isShowing && planDetent == planCollapsedDetent
                )
                .presentationDetents(
                    planHike.preview.isShowing ? [planCollapsedDetent, .medium, .large] : [.medium, .large],
                    selection: $planDetent)
                .interactiveDismissDisabled(planHike.preview.isShowing)
                .presentationBackgroundInteraction(
                    planHike.preview.isShowing ? .enabled(upThrough: planCardDetent) : .automatic)
                .presentationDragIndicator(.visible)
                .onChange(of: planHike.preview.isShowing) { _, showing in
                    planDetent = showing ? planCardDetent : .medium
                }
                .onChange(of: planHike.walkThroughStartTick) { _, _ in
                    if planHike.preview.isShowing { planDetent = planCollapsedDetent }
                }
            }
            .onChange(of: isRecording) { _, nowRecording in
                if !nowRecording, planHike.hikeStarted { planHike.clearRoute() }
            }
            .onChange(of: TurnCueCoordinator.shared.planGuide?.stepIndex, initial: true) { _, step in
                syncPlanGuide(step: step)
            }
            .alert("Recording Recovery Needed", isPresented: $showRecordingRecoveryAlert) {
                Button("Retry Recovery") { recording.retryRecovery() }
                Button("Cancel", role: .cancel) { }
            } message: {
                Text(recording.recoveryIssue?.message
                     ?? "Resolve the preserved recording recovery state before starting another hike.")
            }
            .confirmationDialog(
                "You're already recording at \(conflictAreaName)",
                isPresented: $showConflictAlert,
                titleVisibility: .visible
            ) {
                Button("Stop That Hike & Start Here", role: .destructive) {
                    let trailId = pendingRecordTrailId
                    Task { await stopOtherRecordingThenStart(trailId: trailId) }
                }
                Button("Cancel", role: .cancel) { pendingRecordTrailId = nil }
            } message: {
                Text("Starting a new hike here will save and end your hike at \(conflictAreaName).")
            }
            .alert(
                "Couldn't Save Current Recording",
                isPresented: Binding(
                    get: { recordingSaveFailureMessage != nil },
                    set: { if !$0 { recordingSaveFailureMessage = nil } }
                )
            ) {
                Button("Retry Save") {
                    let trailId = pendingRecordTrailId
                    Task { await stopOtherRecordingThenStart(trailId: trailId) }
                }
                Button("Keep Current Recording", role: .cancel) { pendingRecordTrailId = nil }
            } message: {
                Text(recordingSaveFailureMessage
                     ?? "The current recording is still safe, location observation resumed, and no new hike was started.")
            }
    }
}
