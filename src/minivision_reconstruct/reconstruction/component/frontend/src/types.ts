export type Point = readonly [number, number];
export type Box = readonly [number, number, number, number];
export type ProjectionMatrix = readonly (readonly [number, number, number])[];
export type ObservationState = "observed" | "lost" | "recovered" | "interpolated" | "manual";
export interface Observation {
  readonly source_frame: number; readonly source_time: number; readonly track_id: number;
  readonly class_name: "person" | "bicycle" | "car" | "motorcycle" | "bus" | "truck";
  readonly position: Point | null; readonly bbox: Box | null; readonly state: ObservationState;
  readonly provenance: "automatic" | "reviewer" | "review_interpolation";
  readonly detection_confidence: number | null;
}
export interface SourceFrame { readonly source_frame: number; readonly source_time: number; readonly timestamp_source: string; }
export interface ReplayFrame { readonly replay_frame: number; readonly replay_time: number; readonly source_frame: number; readonly source_time: number; }
export interface RoadReference { readonly feature_id: string; readonly name: string; readonly kind: "lane" | "stop_line" | "crossing" | "monitored_zone" | "road_surface" | "validity_zone"; readonly points: readonly Point[]; }
export type ShapeKind = "surface" | "marking" | "solid_marking" | "crossing" | "arrow" | "label" | "island" | "sidewalk" | "tree" | "building";
export interface SceneShape { readonly shape_id: string; readonly kind: ShapeKind; readonly points: readonly Point[]; readonly label: string; }
export interface Scene {
  readonly schema_version: "1.0"; readonly calibration_id: string; readonly mode: "metric" | "non_metric";
  readonly display_unit: "m" | "relative_units"; readonly bounds: Box; readonly rotation_degrees: number;
  readonly references: readonly RoadReference[]; readonly shapes: readonly SceneShape[]; readonly theme: "warm";
}
export interface Marker {
  readonly marker_id: string; readonly source_frame: number; readonly source_time: number;
  readonly position: Point | null; readonly track_ids: readonly number[]; readonly label: string;
  readonly note: string; readonly reviewer: string; readonly created_at: string;
}
export interface MarkerDocument { readonly schema_version: "1.0"; readonly markers: readonly Marker[]; }
export interface Manifest {
  readonly case_id: string; readonly run_id: string; readonly track_revision: string; readonly calibration_revision: string;
  readonly replay_fps: number; readonly replay_frame_count: number; readonly source_frame_count: number;
  readonly source_width: number; readonly source_height: number; readonly duration_seconds: number;
}
export interface Bundle {
  readonly manifest: Manifest; readonly scene: Scene; readonly markers: MarkerDocument;
  readonly observations: readonly Observation[]; readonly source_frames: readonly SourceFrame[]; readonly replay_frames: readonly ReplayFrame[];
  readonly quality?: QualityReport | null;
  readonly presentation?: { readonly coordinate_space: "image_plane" | "road_plane"; readonly vehicle_width: number | null; readonly image_to_scene: ProjectionMatrix; readonly scene_to_image: ProjectionMatrix } | null;
}
export interface QualityReport {
  readonly scale_verified: boolean; readonly ready_for_review: boolean; readonly validation_max_error_m: number | null;
  readonly issues: readonly { readonly code: string; readonly severity: "blocker" | "warning"; readonly message: string }[];
  readonly observation_flags: readonly { readonly source_frame: number; readonly track_id: number; readonly flags: readonly string[] }[];
}
export interface BundleIndex {
  readonly byFrame: ReadonlyMap<number, readonly Observation[]>;
  readonly byTrack: ReadonlyMap<number, readonly Observation[]>;
  readonly trackIds: readonly number[];
  readonly qualityFlags: ReadonlyMap<string, readonly string[]>;
  /** Display-only steadied positions per track and source frame; the evidence observations are unchanged. */
  readonly steady: ReadonlyMap<number, ReadonlyMap<number, SteadyPoint>>;
  readonly smoothed: ReadonlyMap<number, ReadonlyMap<number, SteadyPoint>>;
}
export interface SteadyPoint {
  /** Smoothed display position in scene units. */
  readonly position: Point;
  /** Heading in scene radians, held from the last movement while stopped; null when the road user never moved. */
  readonly heading: number | null;
  readonly moving: boolean;
  /** True for a short unobserved gap bridged for display; drawn hollow and never cited. */
  readonly filled: boolean;
  /** Never moved: aligned with nearby traffic for display only; no front or back is claimed. */
  readonly axisOnly?: boolean;
}
export interface View { readonly zoom: number; readonly pan: Point; readonly bounds: Box | null; }
export interface DrawOptions { readonly paths: boolean; readonly labels: boolean; readonly features: boolean; readonly markers: boolean; readonly trailSeconds: number | null; readonly focusTrackIds: readonly number[]; readonly tilt: boolean; readonly photo: boolean; readonly incident: boolean; readonly smoothed: boolean; }
/** Top-down road photo for display: a median background warped through the calibration; not evidence. */
export interface Ground { readonly image: CanvasImageSource; readonly width: number; readonly height: number; readonly bounds: Box; readonly rectified: boolean; /** Median projected car box width in scene units; sizes symbols for display only. */ readonly vehicleWidth: number | null; }
/** Axonometric tilt applied after the flat map transform: screen = center + matrix * (flat - center). */
export interface Tilt { readonly center: Point; readonly matrix: readonly [number, number, number, number]; }
export interface MapTransform { readonly scale: number; readonly angle: number; readonly center: Point; readonly screenCenter: Point; /** Image-plane scenes keep image y pointing down on screen. */ readonly flipY?: boolean; }
export interface Hit { readonly trackId: number; readonly point: Point; readonly bounds?: Box; }
export interface MapResult { readonly transform: MapTransform; readonly hits: readonly Hit[]; readonly tilt: Tilt | null; }
export interface SeekRequest { readonly source_frame: number; readonly track_id: number | null; readonly action_id: string; }
export interface ComponentData { readonly bundle_url: string; readonly video_url: string; readonly frame_url: string; readonly reviewer: string; readonly seek: SeekRequest | null; }
export interface SceneSave { readonly document: Scene; readonly reviewer: string; readonly action_id: string; }
export interface MarkerSave { readonly document: MarkerDocument; readonly reviewer: string; readonly action_id: string; }
export type SaveState = { scene_save: SceneSave | null; marker_save: MarkerSave | null; snapshot_request: { readonly source_frame: number; readonly action_id: string } | null; };
/** An incident proposal from the reconstruction (reviewer-rejected ones are left out); never a finding. */
export interface IncidentEvent {
  readonly event_id: string; readonly event_type: string; readonly track_ids: readonly number[];
  readonly start_frame: number; readonly peak_frame: number; readonly end_frame: number;
  readonly location: Point | null; readonly status: string; readonly confidence: string;
}
/** Incident focus for drawing: the proposal, plus road users near it that are drawn faded and unlabelled. */
export interface IncidentFocus { readonly event: IncidentEvent; readonly faded: ReadonlySet<number>; }
/** Crash-window identity states (P03-06b/c). IDs are crash-window IDs, scoped to that run only; estimates are never observations. */
export type CrashIdentityState = "kept" | "relinked" | "estimated" | "uncertain";
export interface CrashIdentity {
  readonly available: boolean; readonly run_id?: string; readonly crash_frame?: number; readonly crash_time_seconds?: number;
  readonly states?: Readonly<Record<string, CrashIdentityState>>;
  /** [source_frame, identity, x1, y1, x2, y2, interpolated] */
  readonly boxes?: readonly (readonly [number, number, number, number, number, number, boolean])[];
  /** [source_frame, identity, x1, y1, x2, y2] */
  readonly estimates?: readonly (readonly [number, number, number, number, number, number])[];
}
export interface CrashIdentityIndex {
  readonly runId: string; readonly crashFrame: number; readonly first: number; readonly last: number;
  readonly states: ReadonlyMap<number, CrashIdentityState>;
  readonly byFrame: ReadonlyMap<number, readonly { readonly id: number; readonly box: Box; readonly estimated: boolean; readonly interpolated: boolean }[]>;
}
