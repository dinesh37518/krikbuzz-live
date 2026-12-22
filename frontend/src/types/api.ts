export interface HealthResponse {
  status: "ok";
  service: string;
  environment: string;
  database: "not_configured" | "configured_unverified";
}
