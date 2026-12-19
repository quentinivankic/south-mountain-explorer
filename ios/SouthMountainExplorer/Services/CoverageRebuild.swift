import Foundation

/// Bump when `computeCoverageStage1/2` change what they compute, so a cached
/// fingerprint from the old algorithm can never suppress a rebuild.
let coverageRebuildAlgorithmVersion = 1

/// Output of the first pure stage of `RecordingService.rebuildCoverageFromHistory`.
struct CoverageRebuildStage1: Sendable {
    let cov: [String: CoverageScore]
    let aggregate: [String: Double]
    let sinceCompletion: [String: Double]
    let nowComplete: [String]
    let combined: [GpsPoint]
    /// Start/end distances for each newly complete trail, for diagnostics logs.
    let endpointDistances: [String: [Double]]
}

/// Output of the second pure stage: history credits to persist.
struct CoverageRebuildStage2: Sendable {
    let creditedByHikeId: [String: [String]]
    let revisitCreditByHikeId: [String: Set<String>]
    let suppressByHikeId: [String: Set<String>]
    let anyOverlap: Bool
}

/// Everything the rebuild reads that can change its result. Equal fingerprints
/// mean the last completed run is still valid for this area.
struct CoverageRebuildFingerprint: Equatable, Sendable {
    let algorithmVersion: Int
    let hikeCount: Int
    let pointCount: Int
    let newestHikeId: String
    let newestEndedAt: Date
    let trailCount: Int
    let trailShapeHash: Int
    let completedTrailIds: Set<String>

    static func make(
        areaHistory: [SavedRecording],
        trails: [Trail],
        completedTrailIds: Set<String>
    ) -> CoverageRebuildFingerprint {
        let newest = areaHistory.max(by: { $0.endedAt < $1.endedAt })
        var hasher = Hasher()
        for trail in trails {
            hasher.combine(trail.id)
            hasher.combine(trail.segments.reduce(0) { $0 + $1.count })
        }
        return CoverageRebuildFingerprint(
            algorithmVersion: coverageRebuildAlgorithmVersion,
            hikeCount: areaHistory.count,
            pointCount: areaHistory.reduce(0) { $0 + $1.path.count },
            newestHikeId: newest?.id ?? "",
            newestEndedAt: newest?.endedAt ?? .distantPast,
            trailCount: trails.count,
            trailShapeHash: hasher.finalize(),
            completedTrailIds: completedTrailIds
        )
    }

    /// Same history and trails, ignoring the completed set.
    func sameHistory(as other: CoverageRebuildFingerprint) -> Bool {
        algorithmVersion == other.algorithmVersion
            && hikeCount == other.hikeCount
            && pointCount == other.pointCount
            && newestHikeId == other.newestHikeId
            && newestEndedAt == other.newestEndedAt
            && trailCount == other.trailCount
            && trailShapeHash == other.trailShapeHash
    }
}

/// In-memory bookkeeping for rebuild runs: a generation token per area (a newer
/// run or a cancelled one makes older results stale) and the fingerprint of the
/// last completed run. Never persisted; a fresh launch recomputes once.
struct CoverageRebuildGate {
    private var generations: [String: Int] = [:]
    private var completed: [String: CoverageRebuildFingerprint] = [:]

    mutating func begin(areaId: String) -> Int {
        let next = (generations[areaId] ?? 0) + 1
        generations[areaId] = next
        return next
    }

    func isCurrent(areaId: String, generation: Int) -> Bool {
        generations[areaId] == generation
    }

    func canSkip(areaId: String, fingerprint: CoverageRebuildFingerprint) -> Bool {
        completed[areaId] == fingerprint
    }

    /// Records a completed run. Ignored when the run went stale.
    /// Also ignored when the live completed set no longer equals the set the run
    /// used (a manual toggle mid-run): the next open must recompute.
    mutating func complete(areaId: String, generation: Int, fingerprint: CoverageRebuildFingerprint,
                           liveCompletedIds: Set<String>) {
        guard isCurrent(areaId: areaId, generation: generation),
              liveCompletedIds == fingerprint.completedTrailIds else { return }
        completed[areaId] = fingerprint
    }
}
