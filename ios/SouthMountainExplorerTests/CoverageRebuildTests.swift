import Foundation
import OSLog
import Testing
@testable import SouthMountainExplorer

// Golden comparison for the off-main coverage rebuild. `referenceRebuild` is the
// ORIGINAL main-actor `rebuildCoverageFromHistory` computation (pre area-load-fix),
// kept verbatim except that singleton reads/writes are replaced by parameters.

private let log = Logger(subsystem: "com.trekdex.app.tests", category: "reference")
nonisolated private let completeThreshold = 0.95
nonisolated private let bufferMeters = 30.0
nonisolated private let sinceCompletionBufferMeters = 10.0

nonisolated private struct RefResult: Equatable {
    let aggregate: [String: Double]
    let sinceCompletion: [String: Double]
    let nowComplete: Set<String>
    /// Compared as sets: the order within a hike's credit list came from Set iteration, which is unspecified.
    let credited: [String: Set<String>]
    let revisit: [String: Set<String>]
    let suppress: [String: Set<String>]
    let anyOverlap: Bool
}

nonisolated private func stampDate(_ iso: String?) -> Date? {
    guard let iso else { return nil }
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f.date(from: iso)
}

nonisolated private func closestPathDistanceMeters(path: [GpsPoint], lat: Double, lon: Double) -> Double {
    var best = Double.infinity
    for p in path where p.count >= 2 {
        let d = haversineDistanceM(lat1: lat, lon1: lon, lat2: p[0], lon2: p[1])
        if d < best { best = d }
    }
    return best
}
nonisolated private func trailEndpointDistances(
    trailId: String,
    trails: [Trail],
    path: [GpsPoint]
) -> (startDist: Double, endDist: Double) {
    guard let trail = trails.first(where: { $0.id == trailId }) else {
        return (-1, -1)
    }
    let startDist: Double = {
        guard let p = trail.segments.first?.first, p.count >= 2 else { return -1 }
        return closestPathDistanceMeters(path: path, lat: p[0], lon: p[1])
    }()
    let endDist: Double = {
        guard let p = trail.segments.last?.last, p.count >= 2 else { return -1 }
        return closestPathDistanceMeters(path: path, lat: p[0], lon: p[1])
    }()
    return (startDist, endDist)
}

nonisolated private func referenceRebuild(areaId: String, areaHistory: [SavedRecording], trails: [Trail], priorStamps: [String: String], newStamp: String) -> RefResult? {
        var combined: [GpsPoint] = []
        for hike in areaHistory { combined.append(contentsOf: hike.path) }
        let cov = measureCoverage(path: combined, trails: trails, bufferMeters: bufferMeters)
        guard !cov.isEmpty else { return nil }
        var aggregate: [String: Double] = [:]
        var endpointsHit: [String: Bool] = [:]   // diagnostics only
        var completesByTid: [String: Bool] = [:]
        for (tid, score) in cov {
            aggregate[tid] = score.fraction
            if score.endpointsVisited { endpointsHit[tid] = true }
            if score.completesTrail { completesByTid[tid] = true }
        }
        let lifetimeLengthCov = measureCoverageByLength(
            path: combined,
            trails: trails,
            bufferMeters: sinceCompletionBufferMeters
        )
        var sinceCompletionAuthoritative: [String: Double] = [:]
        for trail in trails {
            let tid = trail.id
            let completionDate = stampDate(priorStamps[tid])
            guard let completionDate else {
                let value = lifetimeLengthCov[tid] ?? 0
                sinceCompletionAuthoritative[tid] = value
                log.notice("sinceCompletionComputed tid=\(tid, privacy: .public) completionDate=nil postCompletionHikes=\(areaHistory.count) value=\(value)")
                continue
            }
            let postCompletionHikes = areaHistory.filter { $0.startedAt > completionDate }
            if postCompletionHikes.isEmpty {
                sinceCompletionAuthoritative[tid] = 0
                log.notice("sinceCompletionComputed tid=\(tid, privacy: .public) completionDate=\(completionDate.timeIntervalSince1970) postCompletionHikes=0 value=0")
                continue
            }
            let postPath = postCompletionHikes.flatMap(\.path)
            let perTrailCov = measureCoverageByLength(
                path: postPath,
                trails: [trail],
                bufferMeters: sinceCompletionBufferMeters
            )
            let value = perTrailCov[tid] ?? 0
            sinceCompletionAuthoritative[tid] = value
            log.notice("sinceCompletionComputed tid=\(tid, privacy: .public) completionDate=\(completionDate.timeIntervalSince1970) postCompletionHikes=\(postCompletionHikes.count) value=\(value)")
        }
        let nowComplete = aggregate.compactMap { (tid, v) in
            v >= completeThreshold && (completesByTid[tid] ?? false) ? tid : nil
        }
        var completionDates = priorStamps
        for tid in nowComplete where completionDates[tid] == nil { completionDates[tid] = newStamp }
        let alreadyCredited = Set(areaHistory.flatMap { $0.completedTrailIds })
        var pending = Set(nowComplete).subtracting(alreadyCredited)

        var creditedByHikeId: [String: [String]] = [:]
        if !pending.isEmpty {
            var running: [GpsPoint] = []
            for hike in areaHistory {
                if pending.isEmpty { break }
                running.append(contentsOf: hike.path)
                let snapshot = measureCoverage(path: running, trails: trails, bufferMeters: bufferMeters)
                var toCredit: [String] = []
                for tid in pending {
                    if let s = snapshot[tid], s.completesTrail {
                        toCredit.append(tid)
                    }
                }
                if toCredit.isEmpty { continue }
                creditedByHikeId[hike.id, default: []].append(contentsOf: toCredit)
                for t in toCredit { pending.remove(t) }
            }
        }

        // Retro-credit revisits: walk history chronologically per
        // already-completed trail, maintaining an anchor + post-
        // anchor union path. Every time the post-anchor union
        // crosses the completion gate, that hike fired a revisit
        // event. If it isn't already in the hike's
        // `revisitedTrailIds` or `completedTrailIds`, schedule a
        // patch. Same semantics as the live revisit check at
        // stopRecording time — this pass closes the gap for
        // historical hikes that pre-date the symmetric-revisit
        // logic landing.
        var revisitCreditByHikeId: [String: Set<String>] = [:]
        let iso = ISO8601DateFormatter()
        var retroSkippedNoAnchor = 0
        var retroConsidered = 0
        for (tid, progressStamp) in completionDates {
            retroConsidered += 1
            // Anchor: the earliest hike-credit event for this trail
            // (initial completion claimed by a saved hike), with a
            // fallback to the ProgressService completion stamp when
            // no hike has it credited. The fallback covers two real
            // cases that the previous code silently skipped:
            //   (a) The trail was completed under pre-build-13 logic
            //       which didn't enforce the endpoint gate, so no
            //       hike's stop credited it in `completedTrailIds`
            //       even though it sits at fraction >= 0.95 in
            //       CoverageService.
            //   (b) The trail was completed via manual toggle and
            //       no hike has it credited.
            // In both cases, walk forward from the ProgressService
            // stamp and look for the first hike whose post-stamp
            // union path covers the trail to 0.95 + endpoints.
            var initialAnchor: Date? = nil
            for hike in areaHistory {
                if hike.completedTrailIds.contains(tid) {
                    if initialAnchor == nil || hike.endedAt < initialAnchor! {
                        initialAnchor = hike.endedAt
                    }
                }
            }
            if initialAnchor == nil {
                initialAnchor = iso.date(from: progressStamp)
            }
            guard var anchor = initialAnchor else {
                retroSkippedNoAnchor += 1
                continue
            }

            var postAnchor: [GpsPoint] = []
            for hike in areaHistory where hike.endedAt > anchor {
                postAnchor.append(contentsOf: hike.path)
                guard let s = measureCoverage(
                    path: postAnchor,
                    trails: trails,
                    bufferMeters: bufferMeters
                )[tid], s.completesTrail else {
                    continue
                }
                let alreadyClaimed = hike.completedTrailIds.contains(tid)
                    || hike.revisitedTrailIds.contains(tid)
                if !alreadyClaimed {
                    revisitCreditByHikeId[hike.id, default: []].insert(tid)
                }
                anchor = hike.endedAt
                postAnchor = []
            }
        }

        // Diagnostic summary of the retro-credit pass so the next
        // diag bundle reveals what the rebuild actually did. Without
        // this, debugging "why didn't my history heal" is opaque.
        log.notice("rebuildCoverageFromHistory area=\(areaId, privacy: .public) hikes=\(areaHistory.count) completedTrails=\(retroConsidered) newRevisitCredits=\(revisitCreditByHikeId.values.map(\.count).reduce(0, +)) newCompletionCredits=\(creditedByHikeId.values.map(\.count).reduce(0, +)) skippedNoAnchor=\(retroSkippedNoAnchor)")

        // Per-trail snapshot so a "previously completed going crazy"
        // bundle reveals, for each currently-complete trail, whether
        // the all-time union math thinks the trail is genuinely
        // covered + which hike (or fallback) provides the revisit
        // anchor. Lets a future investigation answer "did this trail
        // ever actually get covered, or is the gate firing on
        // coincidence?" without re-hiking. Bounded by the area's
        // completed-trail count (typically < 50).
        //
        // Two anchors logged per trail:
        // - `earliestAnchor` — first hike whose stop credited the
        //   trail as completed. Used by the retro-credit forward-walk
        //   pass above.
        // - `latestAnchor` — most recent hike that claims the trail
        //   in EITHER completedTrailIds OR revisitedTrailIds. Used by
        //   the live `computeRevisits` gate at every stopRecording.
        //   This is the one that determines whether *today's* hike
        //   re-fires a revisit, so it's the more diagnostic of the
        //   two when a user reports "I didn't even walk that today."
        //
        // Also logs the all-time union fraction at three buffer
        // widths (30m default + 15m + 10m). If a trail reads 1.0 at
        // 30m but drops sharply at 15m/10m, the gate is firing
        // because the user's GPS path runs *parallel to* the trail
        // 15-30m away (dense network coincidence), not on it. If
        // fraction stays high at 10m, the GPS path is genuinely on
        // top of the trail's polyline — the user walked it (perhaps
        // not knowing the trail's name) or two OSM ways share
        // geometry.
        let cov15 = measureCoverage(path: combined, trails: trails, bufferMeters: 15.0)
        let cov10 = measureCoverage(path: combined, trails: trails, bufferMeters: 10.0)
        // Coverage measured against the LATEST hike's path alone (not
        // the all-time union). Lets us tell whether the most recent
        // hike's GPS path *by itself* covered each trail — vs the
        // union math crediting it via cumulative post-anchor history.
        // If `latestFrac10` for a trail is high → the latest hike
        // physically traversed the trail. If low → the latest hike
        // didn't, but cumulative history did, which is how older-
        // anchor / multi-hike-cumulative revisit credits surface.
        // `mostRecentHike` = chronologically newest hike in this area
        // (by startedAt), which differs from `latestAnchor` below: the
        // anchor only counts hikes that *claim* the trail, while this
        // is just "the last hike you logged here." For the user's
        // open question — "did today's hike's path alone cover that
        // trail?" — this is the path we want.
        let mostRecentHike = areaHistory.max(by: { $0.startedAt < $1.startedAt })
        let mostRecentHikePath = mostRecentHike?.path ?? []
        let mostRecentHikeId = mostRecentHike?.id ?? "none"
        let latestCov30 = measureCoverage(path: mostRecentHikePath, trails: trails, bufferMeters: 30.0)
        let latestCov15 = measureCoverage(path: mostRecentHikePath, trails: trails, bufferMeters: 15.0)
        let latestCov10 = measureCoverage(path: mostRecentHikePath, trails: trails, bufferMeters: 10.0)
        // Per-hike 10m coverage precomputed once per past hike so the
        // trailHikeContribution log below is O(hikes × completedTrails)
        // lookups, not O(hikes × completedTrails) measureCoverage calls.
        let sortedHikes = areaHistory.sorted { $0.startedAt < $1.startedAt }
        let perHikeCov10: [(SavedRecording, [String: CoverageScore])] = sortedHikes.map {
            ($0, measureCoverage(path: $0.path, trails: trails, bufferMeters: 10.0))
        }
        for (tid, progressStamp) in completionDates {
            let score = cov[tid]
            let frac30 = score?.fraction ?? -1
            let frac15 = cov15[tid]?.fraction ?? -1
            let frac10 = cov10[tid]?.fraction ?? -1
            let latestFrac30 = latestCov30[tid]?.fraction ?? -1
            let latestFrac15 = latestCov15[tid]?.fraction ?? -1
            let latestFrac10 = latestCov10[tid]?.fraction ?? -1
            let endpointsHit = score?.endpointsVisited ?? false
            let (startDist, endDist) = trailEndpointDistances(trailId: tid, trails: trails, path: combined)

            // Earliest anchor — first hike to credit the trail
            // complete. Matches the retro-credit pass's anchor
            // selection.
            var earliestHikeId = "none"
            var earliestAt: TimeInterval = -1
            for hike in areaHistory where hike.completedTrailIds.contains(tid) {
                if earliestAt < 0 || hike.endedAt.timeIntervalSince1970 < earliestAt {
                    earliestHikeId = hike.id
                    earliestAt = hike.endedAt.timeIntervalSince1970
                }
            }
            let earliestSource: String
            if earliestAt < 0 {
                earliestSource = "progressFallback"
                earliestAt = iso.date(from: progressStamp)?.timeIntervalSince1970 ?? -1
            } else {
                earliestSource = "hike"
            }

            // Latest anchor — same logic as `latestCompletionAnchor`
            // (the static helper used by computeRevisits). Picks the
            // MOST RECENT hike whose completedTrailIds OR
            // revisitedTrailIds contains the trail.
            var latestHikeId = "none"
            var latestAt: TimeInterval = -1
            for hike in areaHistory where hike.completedTrailIds.contains(tid)
                || hike.revisitedTrailIds.contains(tid)
            {
                if latestAt < 0 || hike.endedAt.timeIntervalSince1970 > latestAt {
                    latestHikeId = hike.id
                    latestAt = hike.endedAt.timeIntervalSince1970
                }
            }
            let latestSource: String
            if latestAt < 0 {
                latestSource = "progressFallback"
                latestAt = iso.date(from: progressStamp)?.timeIntervalSince1970 ?? -1
            } else {
                latestSource = "hike"
            }

            log.notice("trailCompletionState tid=\(tid, privacy: .public) frac30=\(frac30) frac15=\(frac15) frac10=\(frac10) latestHikeFrac30=\(latestFrac30) latestHikeFrac15=\(latestFrac15) latestHikeFrac10=\(latestFrac10) startDist=\(startDist)m endDist=\(endDist)m endpointsHit=\(endpointsHit) mostRecentHikeId=\(mostRecentHikeId, privacy: .public) earliestAnchor=\(earliestSource, privacy: .public)/\(earliestHikeId, privacy: .public)@\(earliestAt) latestAnchor=\(latestSource, privacy: .public)/\(latestHikeId, privacy: .public)@\(latestAt)")

            // Per-hike contribution at the 10m buffer. Lets us tell
            // whether the all-time union coverage came from one or
            // two hikes that genuinely walked the trail, or from
            // many hikes each accidentally contributing a few percent
            // via parallel walking / OSM polyline overlap. One log
            // line per (trail, hike) pair, ordered chronologically.
            for (hike, hikeCov) in perHikeCov10 {
                let perHikeFrac = hikeCov[tid]?.fraction ?? -1
                log.notice("trailHikeContribution tid=\(tid, privacy: .public) hikeId=\(hike.id, privacy: .public) startedAt=\(hike.startedAt.timeIntervalSince1970) frac10=\(perHikeFrac)")
            }
        }

        // Retro-suppress wrongly-credited revisits. Walks history
        // chronologically and applies the same tipping check used by
        // the live computeRevisits gate (PR #104): for each hike's
        // revisitedTrailIds, suppress trails whose cumulative
        // post-anchor union WITHOUT this hike was already past the
        // gate. Cleans up false revisit credits accumulated under
        // pre-tipping logic — the "today's hike got credit for trails
        // I didn't walk today" symptom. Forward propagation: each
        // hike's anchor is computed against the cleaned simulated
        // history, so suppressing hike B's wrong credit correctly
        // moves the anchor back for hike C's evaluation. Idempotent.
        var suppressByHikeId: [String: Set<String>] = [:]
        var simulated: [SavedRecording] = []
        // uniquingKeysWith, NOT uniqueKeysWithValues — the latter traps on a
        // duplicate key. Trail ids are canonicalized on load (a trailing
        // "-<digits>" is stripped), so two distinct ids can collapse to the same
        // canonical id, and areas without published geom build ids from slugged
        // OSM names on device. A trap here would fire every time the user
        // reopened that area, with no way out but deleting the app. The
        // publisher already guards this data-side; this is the app-side half.
        let trailsById = Dictionary(trails.map { ($0.id, $0) },
                                    uniquingKeysWith: { first, _ in first })
        for hike in areaHistory.sorted(by: { $0.startedAt < $1.startedAt }) {
            // Fold in any credits this rebuild just added so the
            // simulated history reflects the post-rebuild state, not
            // the pre-rebuild one.
            var hikeCompleted = Set(hike.completedTrailIds)
            if let extras = creditedByHikeId[hike.id] { hikeCompleted.formUnion(extras) }
            var hikeRevisited = Set(hike.revisitedTrailIds)
            if let extras = revisitCreditByHikeId[hike.id] { hikeRevisited.formUnion(extras) }

            var keptRevisited: Set<String> = []
            var suppressedHere: Set<String> = []
            for tid in hikeRevisited {
                guard let trail = trailsById[tid] else {
                    keptRevisited.insert(tid)
                    continue
                }
                var anchorDate: Date = .distantPast
                for prior in simulated where prior.completedTrailIds.contains(tid)
                    || prior.revisitedTrailIds.contains(tid)
                {
                    if prior.endedAt > anchorDate { anchorDate = prior.endedAt }
                }
                var postAnchorWithoutH: [GpsPoint] = []
                for prior in simulated where prior.startedAt > anchorDate {
                    postAnchorWithoutH.append(contentsOf: prior.path)
                }
                let withoutScore = measureCoverage(
                    path: postAnchorWithoutH,
                    trails: [trail],
                    bufferMeters: bufferMeters
                )[tid]
                let alreadyEligible: Bool = withoutScore.map { $0.completesTrail } ?? false
                // Symmetric check: does post-anchor WITH this hike's
                // path actually cross the gate? If not, this hike
                // didn't earn the credit under tipping semantics —
                // the only reason it has the credit at all is because
                // yesterday's pre-PR-#104 stopRecording used a looser
                // anchor (anchor walked all the way back to an
                // earlier hike that hadn't itself credited the trail,
                // making post-anchor huge). Cleanup needs to apply
                // the FULL tipping check, not just "was it already
                // eligible." Otherwise hikes whose contribution
                // doesn't push cumulative past the gate keep wrong
                // credits.
                var postAnchorWithH = postAnchorWithoutH
                postAnchorWithH.append(contentsOf: hike.path)
                let withScore = measureCoverage(
                    path: postAnchorWithH,
                    trails: [trail],
                    bufferMeters: bufferMeters
                )[tid]
                let crossesWithH: Bool = withScore.map { $0.completesTrail } ?? false
                if alreadyEligible || !crossesWithH {
                    suppressedHere.insert(tid)
                    let reason = alreadyEligible ? "alreadyTippedBeforeHike" : "doesNotTipWithHike"
                    let withoutFrac = withoutScore?.fraction ?? -1
                    let withFrac = withScore?.fraction ?? -1
                    log.notice("revisitSuppressed hikeId=\(hike.id, privacy: .public) tid=\(tid, privacy: .public) reason=\(reason, privacy: .public) fracWithoutHike=\(withoutFrac) fracWithHike=\(withFrac)")
                } else {
                    keptRevisited.insert(tid)
                }
            }
            if !suppressedHere.isEmpty {
                suppressByHikeId[hike.id] = suppressedHere
            }
            simulated.append(SavedRecording(
                id: hike.id,
                areaId: hike.areaId,
                startedAt: hike.startedAt,
                endedAt: hike.endedAt,
                distanceMi: hike.distanceMi,
                durationSeconds: hike.durationSeconds,
                completedTrailIds: Array(hikeCompleted),
                path: hike.path,
                trailId: hike.trailId,
                revisitedTrailIds: Array(keptRevisited)
            ))
        }
        let totalSuppressed = suppressByHikeId.values.map(\.count).reduce(0, +)
        if totalSuppressed > 0 {
            log.notice("revisitCleanup area=\(areaId, privacy: .public) suppressed=\(totalSuppressed) hikesAffected=\(suppressByHikeId.count)")
        }

        // Also run when any of this area's records has an overlap between its
        // completed and revisited arrays — a trail can't be both, and such a
        // record needs healing even if this pass produced no new credits.
        let anyOverlap = areaHistory.contains {
            !Set($0.revisitedTrailIds).isDisjoint(with: $0.completedTrailIds)
        }
        return RefResult(aggregate: aggregate, sinceCompletion: sinceCompletionAuthoritative,
                         nowComplete: Set(nowComplete), credited: creditedByHikeId.mapValues(Set.init),
                         revisit: revisitCreditByHikeId, suppress: suppressByHikeId, anyOverlap: anyOverlap)
    }

// MARK: - Synthetic data

nonisolated private struct Lcg {
    var state: UInt64
    mutating func next() -> Double {
        state = state &* 6364136223846793005 &+ 1442695040888963407
        return Double(state >> 33) / Double(1 << 31)
    }
}

/// Eight straight-ish trails laid on a small grid, ~0.0003 deg per node.
nonisolated private func syntheticTrails() -> [Trail] {
    (0..<8).map { i in
        let baseLat = 33.35 + Double(i) * 0.0009
        let nodes: [[Double]] = (0..<60).map { n in [baseLat, -112.0 + Double(n) * 0.0003] }
        return Trail(id: "t\(i)", name: "Trail \(i)", distanceMi: 1, difficulty: .easy, segments: [nodes])
    }
}

/// Twelve hikes, each walking a rotating subset of trails with GPS jitter.
nonisolated private func syntheticHistory(trails: [Trail]) -> [SavedRecording] {
    var rng = Lcg(state: 42)
    var hikes: [SavedRecording] = []
    for h in 0..<12 {
        var path: [GpsPoint] = []
        let walked = [h % 8, (h * 3 + 1) % 8, (h + 5) % 8]
        for ti in Set(walked) {
            // Half the hikes only walk the first 40 nodes of a trail so completion needs several hikes.
            let nodes = trails[ti].segments[0]
            let limit = h % 2 == 0 ? nodes.count : 40
            for n in nodes.prefix(limit) {
                for _ in 0..<4 {
                    path.append([n[0] + (rng.next() - 0.5) * 0.00008,
                                 n[1] + (rng.next() - 0.5) * 0.00008,
                                 Double(h * 100_000 + path.count * 1000)])
                }
            }
        }
        let start = Date(timeIntervalSince1970: 1_700_000_000 + Double(h) * 86_400)
        hikes.append(SavedRecording(
            id: "h\(h)", areaId: "area",
            startedAt: start, endedAt: start.addingTimeInterval(3600),
            distanceMi: 3, durationSeconds: 3600,
            completedTrailIds: h == 2 ? ["t2"] : [],
            path: path, trailId: nil,
            // A deliberately wrong revisit credit to exercise the suppression pass.
            revisitedTrailIds: h == 9 ? ["t1"] : []
        ))
    }
    return hikes
}


nonisolated private func stamps() -> [String: String] {
    // t2 credited by hike h2; t0 and t4 completed by manual toggle before most hikes.
    let isoFormatter = ISO8601DateFormatter()
    return [
        "t0": isoFormatter.string(from: Date(timeIntervalSince1970: 1_700_000_000 + 2 * 86_400)),
        "t2": isoFormatter.string(from: Date(timeIntervalSince1970: 1_700_000_000 + 2 * 86_400 + 3600)),
        "t4": isoFormatter.string(from: Date(timeIntervalSince1970: 1_700_000_000 - 86_400)),
    ]
}

nonisolated private func newRun(_ history: [SavedRecording], _ trails: [Trail], _ prior: [String: String], _ newStamp: String) -> RefResult? {
    guard let s1 = RecordingService.computeCoverageStage1(
        areaHistory: history, trails: trails,
        completionDates: prior.compactMapValues { stampDate($0) }
    ) else { return nil }
    var completions = prior
    for tid in s1.nowComplete where completions[tid] == nil { completions[tid] = newStamp }
    guard let s2 = RecordingService.computeCoverageStage2(
        areaId: "area", areaHistory: history, trails: trails, stage1: s1, completionDates: completions
    ) else { return nil }
    return RefResult(aggregate: s1.aggregate, sinceCompletion: s1.sinceCompletion,
                     nowComplete: Set(s1.nowComplete), credited: s2.creditedByHikeId.mapValues(Set.init),
                     revisit: s2.revisitCreditByHikeId, suppress: s2.suppressByHikeId,
                     anyOverlap: s2.anyOverlap)
}

// MARK: - Tests

struct CoverageRebuildTests {
    private let newStamp = "2023-12-01T00:00:00Z"

    @Test func goldenNewMatchesOriginal() throws {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        #expect(history.reduce(0) { $0 + $1.path.count } > 2000)
        let old = try #require(referenceRebuild(areaId: "area", areaHistory: history, trails: trails,
                                                priorStamps: stamps(), newStamp: newStamp))
        let new = try #require(newRun(history, trails, stamps(), newStamp))
        #expect(new == old)
        // The scenario must actually exercise the passes, not compare empties.
        #expect(!old.nowComplete.isEmpty)
        #expect(!old.sinceCompletion.isEmpty)
        #expect(!(old.credited.isEmpty && old.revisit.isEmpty && old.suppress.isEmpty))
    }

    @Test func goldenWithNoPriorCompletions() throws {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        let old = try #require(referenceRebuild(areaId: "area", areaHistory: history, trails: trails,
                                                priorStamps: [:], newStamp: newStamp))
        let new = try #require(newRun(history, trails, [:], newStamp))
        #expect(new == old)
    }

    @Test func fingerprintGateSkipsUnchangedAndRecomputesOnChange() {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        let done: Set<String> = ["t0", "t2"]
        var gate = CoverageRebuildGate()
        let fp = CoverageRebuildFingerprint.make(areaHistory: history, trails: trails, completedTrailIds: done)
        let g1 = gate.begin(areaId: "area")
        #expect(!gate.canSkip(areaId: "area", fingerprint: fp))   // first run does work
        gate.complete(areaId: "area", generation: g1, fingerprint: fp, liveCompletedIds: done)
        _ = gate.begin(areaId: "area")
        #expect(gate.canSkip(areaId: "area", fingerprint: fp))    // unchanged: skip
        // Changed hike count
        let fewer = CoverageRebuildFingerprint.make(areaHistory: Array(history.dropLast()), trails: trails, completedTrailIds: done)
        #expect(!gate.canSkip(areaId: "area", fingerprint: fewer))
        // Changed trail set
        let fewerTrails = CoverageRebuildFingerprint.make(areaHistory: history, trails: Array(trails.dropLast()), completedTrailIds: done)
        #expect(!gate.canSkip(areaId: "area", fingerprint: fewerTrails))
        // Changed completed set
        let more = CoverageRebuildFingerprint.make(areaHistory: history, trails: trails, completedTrailIds: done.union(["t5"]))
        #expect(!gate.canSkip(areaId: "area", fingerprint: more))
        // Changed algorithm version
        let otherVersion = CoverageRebuildFingerprint(
            algorithmVersion: fp.algorithmVersion + 1, hikeCount: fp.hikeCount, pointCount: fp.pointCount,
            newestHikeId: fp.newestHikeId, newestEndedAt: fp.newestEndedAt, trailCount: fp.trailCount,
            trailShapeHash: fp.trailShapeHash, completedTrailIds: fp.completedTrailIds)
        #expect(!gate.canSkip(areaId: "area", fingerprint: otherVersion))
        // Other areas are independent
        #expect(!gate.canSkip(areaId: "other", fingerprint: fp))
    }

    @Test func staleRunIsIgnored() {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        let fp = CoverageRebuildFingerprint.make(areaHistory: history, trails: trails, completedTrailIds: [])
        var gate = CoverageRebuildGate()
        let first = gate.begin(areaId: "area")
        let second = gate.begin(areaId: "area")      // area reopened
        #expect(!gate.isCurrent(areaId: "area", generation: first))
        #expect(gate.isCurrent(areaId: "area", generation: second))
        gate.complete(areaId: "area", generation: first, fingerprint: fp, liveCompletedIds: [])   // stale completion
        #expect(!gate.canSkip(areaId: "area", fingerprint: fp))             // must not poison the cache
        gate.complete(areaId: "area", generation: second, fingerprint: fp, liveCompletedIds: [])
        #expect(gate.canSkip(areaId: "area", fingerprint: fp))
    }
    @Test func midRunCompletedSetToggleIsNotRecorded() {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        let used: Set<String> = ["t0", "t2"]
        let fp = CoverageRebuildFingerprint.make(areaHistory: history, trails: trails, completedTrailIds: used)
        var gate = CoverageRebuildGate()
        let g = gate.begin(areaId: "area")
        // User toggled t2 off while the run was computing.
        gate.complete(areaId: "area", generation: g, fingerprint: fp, liveCompletedIds: ["t0"])
        #expect(!gate.canSkip(areaId: "area", fingerprint: fp))
        let live = CoverageRebuildFingerprint.make(areaHistory: history, trails: trails, completedTrailIds: ["t0"])
        #expect(!gate.canSkip(areaId: "area", fingerprint: live))
        gate.complete(areaId: "area", generation: g, fingerprint: fp, liveCompletedIds: used)
        #expect(gate.canSkip(areaId: "area", fingerprint: fp))
    }

    @Test func cancelledComputationReturnsNil() async {
        let trails = syntheticTrails()
        let history = syntheticHistory(trails: trails)
        let task = Task.detached {
            while !Task.isCancelled { await Task.yield() }
            return RecordingService.computeCoverageStage1(areaHistory: history, trails: trails, completionDates: [:])
        }
        task.cancel()
        #expect(await task.value == nil)
    }
}
