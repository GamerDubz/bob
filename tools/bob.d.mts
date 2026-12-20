export type Format = "glb" | "obj" | "stl";
export type Vector = [number, number, number];

export interface SessionOptions {
  executable?: string;
  unit?: "m" | "mm" | "cm" | "um" | "ft" | "in";
  /** Milliseconds per request. */
  timeout?: number;
  /** Aborting terminates the session and rejects active and queued requests. */
  signal?: AbortSignal;
}

export interface Part {
  verts: number;
  faces: number;
  edges?: number;
  tris: number;
  watertight: boolean;
  approximate?: boolean;
  open_at?: Vector;
  euler?: number;
  signed_volume?: number | null;
  degenerate_faces?: number;
  nan_verts?: number;
  size?: Vector;
  consistent_winding?: boolean;
  boundary_edges: number;
  non_manifold_edges: number;
  components: number;
  genus: number;
  volume: number | null;
  surface_area: number | null;
  bbox_min: Vector;
  bbox_max: Vector;
  material: string;
}

export interface Report {
  ok: true;
  parts: Record<string, Part>;
  unit: string;
  log: string[];
  used: string[];
  instances: number;
  revision: number;
  export_current: boolean;
  preview_current: boolean;
}

export interface Edit {
  revision?: number;
}

export interface Output extends Edit {
  script?: string;
  part?: string;
}

export interface Asset {
  report: Report;
  data: Uint8Array;
}

export class BobError extends Error {
  constructor(message: string, revision?: number);
  readonly revision: number | undefined;
}

export class BobTransportError extends BobError {}
export class BobTimeoutError extends BobTransportError {}

export interface Session {
  eval(script: string, options?: Edit): Promise<Report>;
  query(script: string, options?: Edit): Promise<Report>;
  inspect(): Promise<Report>;
  lint(): Promise<Report>;
  checkpoint(name: string): Promise<Report>;
  rollback(name?: string): Promise<Report>;
  undo(): Promise<Report>;
  redo(): Promise<Report>;
  reset(): Promise<Report>;
  export(format: Format, options?: Output): Promise<Asset>;
  /** Terminates the child and cancels active and queued requests. */
  close(): Promise<void>;
}

export function openSession(options?: SessionOptions): Promise<Session>;
export function evaluate(script: string, format?: undefined, options?: SessionOptions): Promise<Report>;
export function evaluate(script: string, format: Format, options?: SessionOptions): Promise<Asset>;
