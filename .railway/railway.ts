// The Railway project as code: its four services, the database volume and
// the names of every variable. Imported from the live project with
// `railway config pull`; see docs/deployment-railway.md, "Configuration as code".
//
// Railway does not read this file when it deploys. It takes effect only when
// someone runs `railway config apply`, and an apply DELETES what this file
// leaves out. Read `railway config plan` first, every time.
//
// preserve() keeps the value that is set on Railway. No secret is in this file
// and none may be added to it.
import { defineRailway, github, postgres, preserve, project, service, volume } from "railway/iac";

export default defineRailway(() => {
  const aipmRag = github("eniolaomotee/aipm-rag", { checkSuites: false });

  const Postgres = postgres("Postgres", { region: "europe-west4-drams3a" });
  Postgres.networking = { privateNetworkEndpoint: "postgres" };
  const postgresVolume = volume("postgres-volume", {
    alerts: { usage: { "100": {}, "80": {}, "95": {} } },
    allowOnlineResize: true,
    region: "europe-west4-drams3a",
    sizeMB: 5000,
  });
  const web = service("web", {
    source: aipmRag,
    replicas: { "europe-west4-drams3a": 1 },
    env: {
      API_UPSTREAM: preserve(),
      CADDYFILE: "deploy/Caddyfile.railway",
      PORT: preserve(),
      RAILWAY_DOCKERFILE_PATH: "deploy/Dockerfile.web",
    },
  });
  const aipmRag2 = service("aipm-rag", {
    source: aipmRag,
    healthcheck: "/health",
    healthcheckTimeout: 300,
    replicas: { "europe-west4-drams3a": 1 },
    env: {
      AIPM_API_MAX_CONCURRENT: preserve(),
      AIPM_API_SHARED_STATE: preserve(),
      AIPM_AUTH_ADMIN_EMAILS: preserve(),
      AIPM_AUTH_LINK_BASE_URL: preserve(),
      AIPM_AUTH_MODE: preserve(),
      AIPM_BREVO_API_KEY: preserve(),
      AIPM_DIGEST_ACCOUNT: preserve(),
      AIPM_PUBLIC_SCHEDULES: preserve(),
      AIPM_EMAIL_FROM: preserve(),
      AIPM_EMAIL_MODE: preserve(),
      AIPM_ENV: preserve(),
      AIPM_GENERAL_ANSWERS: preserve(),
      AIPM_MODEL_ALLOW_EXTERNAL: preserve(),
      AIPM_MODEL_API_KEY: preserve(),
      AIPM_MODEL_BASE_URL: preserve(),
      AIPM_MODEL_NAME: preserve(),
      AIPM_MODEL_PROVIDER: preserve(),
      AIPM_WORKFLOWS: preserve(),
      APP_DB_PASSWORD: preserve(),
      APP_DB_USER: preserve(),
      DB_HOST: preserve(),
      DB_NAME: preserve(),
      DB_PORT: preserve(),
      FORWARDED_ALLOW_IPS: preserve(),
      PORT: preserve(),
      RAILWAY_DOCKERFILE_PATH: "deploy/Dockerfile.api",
      SERVING_DB_PASSWORD: preserve(),
      SERVING_DB_USER: preserve(),
    },
  });

  // Hermes Agent with the four digest jobs (docs/hermes.md, "On a server").
  // It holds the Jira token and the job account's password; the API does not.
  const hermes = service("hermes", {
    source: aipmRag,
    replicas: { "europe-west4-drams3a": 1 },
    env: {
      AIPM_API_EMAIL: preserve(),
      AIPM_API_PASSWORD: preserve(),
      AIPM_API_URL: preserve(),
      AIPM_DIGEST_HAND_IN: preserve(),
      AIPM_DIGEST_RUN_AT_START: preserve(),
      AIPM_DIGEST_TIMEZONE: preserve(),
      AIPM_JIRA_EMAIL: preserve(),
      AIPM_JIRA_PROJECT: preserve(),
      AIPM_JIRA_SITE: preserve(),
      AIPM_JIRA_TOKEN: preserve(),
      AIPM_SAVED_SCHEDULE_ID: preserve(),
      HERMES_JOBS_TIMEZONE: preserve(),
      RAILWAY_DOCKERFILE_PATH: "deploy/Dockerfile.hermes",
    },
  });

  return project("affectionate-unity", {
    resources: [web, Postgres, aipmRag2, hermes, postgresVolume],
  });
});
