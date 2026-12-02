import SwiftUI

/// Button style for the controls that float over the map: glass on iOS 26 and
/// later, a plain bordered button before.
struct NativeFloatingButtonStyle: ViewModifier {
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.buttonStyle(.glass)
        } else {
            content.buttonStyle(.bordered)
        }
    }
}

/// Prominent variant used for the "Show list" button.
struct NativeFloatingProminentStyle: ViewModifier {
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.buttonStyle(.glass)
        } else {
            content.buttonStyle(.borderedProminent)
        }
    }
}

/// Close, options and favorite buttons across the top of the map, built from
/// stock buttons and a stock menu. They stay on the map (not in the sheet) so
/// Close keeps working while the sheet is hidden.
struct NativeMapControls: View {
    let areaId: String
    let area: Area?
    let selectedTrail: Trail?
    @Binding var mapStyle: MapStylePreference
    @Binding var showAllParking: Bool
    let isFavorite: Bool
    let trackingMode: MapTrackingMode
    let onCycleTracking: () -> Void
    let onRecenter: () -> Void
    let onClose: () -> Void
    let onToggleFavorite: () -> Void
    let onExportTrail: (Trail) -> Void
    let onExportArea: () -> Void
    let onReport: (Trail) -> Void
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        HStack {
            Button(action: onClose) {
                Image(systemName: "xmark")
            }
            .accessibilityLabel("Close Area")
            .accessibilityIdentifier("area-close-button")
            Spacer()
            Menu {
                Picker("Map Style", selection: $mapStyle) {
                    ForEach(MapStylePreference.allCases) { style in
                        Text(style.label).tag(style)
                    }
                }
                Toggle(isOn: $showAllParking) {
                    Label("Show All Parking", systemImage: "parkingsign.circle")
                }
                .disabled(area?.parking?.isEmpty ?? true)
                Divider()
                if let trail = selectedTrail {
                    Button {
                        onExportTrail(trail)
                    } label: {
                        Label("Export \u{201C}\(trail.name)\u{201D} as GPX",
                              systemImage: "square.and.arrow.up")
                    }
                    Button {
                        onReport(trail)
                    } label: {
                        Label("Report a problem with this trail",
                              systemImage: "exclamationmark.bubble")
                    }
                } else {
                    Button(action: onExportArea) {
                        Label("Export All Trails as GPX", systemImage: "square.and.arrow.up")
                    }
                    .disabled(area == nil)
                }
            } label: {
                Image(systemName: "ellipsis")
            }
            .accessibilityLabel("Area Options")
            .accessibilityIdentifier("area-map-options-button")
            Button(action: onToggleFavorite) {
                Image(systemName: isFavorite ? "heart.fill" : "heart")
                    .foregroundStyle(isFavorite ? .red : .primary)
            }
            .accessibilityLabel(isFavorite ? "Remove from Saved Areas" : "Save Area")
            .accessibilityIdentifier("area-map-favorite-button")
        }
        // Locate and recenter float in a column under the top row, on the map,
        // so the sheet below runs the full width. Overlay: it does not change
        // the height the area screen measures for this cluster.
        .overlay(alignment: .topTrailing) {
            let layout = dynamicTypeSize.isAccessibilitySize
                ? AnyLayout(HStackLayout(spacing: 8)) : AnyLayout(VStackLayout(spacing: 8))
            layout {
                Button(action: onCycleTracking) {
                    Image(systemName: trackingMode.symbol)
                }
                .accessibilityLabel(trackingMode.accessibilityLabel)
                .accessibilityIdentifier("area-tracking-button")
                Button(action: onRecenter) {
                    Image(systemName: "location.fill.viewfinder")
                }
                .accessibilityLabel("Recenter on my location")
                .accessibilityIdentifier("area-recenter-button")
            }
            .offset(y: dynamicTypeSize.isAccessibilitySize ? 96 : 56)
        }
        .modifier(NativeFloatingButtonStyle())
        .buttonBorderShape(.circle)
        .controlSize(.large)
        .padding(.horizontal, 20)
        .padding(.top, 8)
        .safeAreaPadding(.top)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("area-map-controls")
    }
}
