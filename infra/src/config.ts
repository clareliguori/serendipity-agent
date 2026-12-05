import * as fs from "fs";

export interface ReportSchedule {
  /** Day of week in EventBridge cron form, e.g. "THU" */
  readonly dayOfWeek: string;
  /** 24-hour local time, e.g. "06:00" */
  readonly time: string;
  /** Run every N weeks, counted from startDate */
  readonly everyWeeks: number;
  /** First run date (YYYY-MM-DD). Must fall on dayOfWeek. */
  readonly startDate: string;
}

export interface ReportConfig {
  /** Short name used in resource names, email subjects, and filenames, e.g. "BI" */
  readonly name: string;
  /** Parameters file name under parametersPrefix, e.g. "BI interests.md" */
  readonly parametersFile: string;
  readonly schedule: ReportSchedule;
}

export interface SerendipityConfig {
  readonly account: string;
  readonly region: string;
  /** Bucket the Obsidian vault is synced to */
  readonly vaultBucket: string;
  /** Key prefix of the folder holding the parameters files, ending in "/" */
  readonly parametersPrefix: string;
  /** SES-verified address used as both sender and recipient */
  readonly emailAddress: string;
  /** IANA timezone for schedules, e.g. "America/Los_Angeles" */
  readonly timezone: string;
  readonly reports: ReportConfig[];
}

const DAYS = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];

function fail(message: string): never {
  throw new Error(`Invalid serendipity config: ${message}`);
}

function requireString(obj: Record<string, unknown>, key: string, where: string): string {
  const value = obj[key];
  if (typeof value !== "string" || value.length === 0) {
    fail(`${where}.${key} must be a non-empty string`);
  }
  return value;
}

export function parseConfig(raw: unknown): SerendipityConfig {
  if (typeof raw !== "object" || raw === null) fail("expected a JSON object");
  const obj = raw as Record<string, unknown>;

  const account = requireString(obj, "account", "config");
  if (!/^\d{12}$/.test(account)) fail("config.account must be a 12-digit AWS account ID");
  const parametersPrefix = requireString(obj, "parametersPrefix", "config");
  if (!parametersPrefix.endsWith("/")) fail('config.parametersPrefix must end with "/"');

  if (!Array.isArray(obj.reports) || obj.reports.length === 0) {
    fail("config.reports must be a non-empty array");
  }
  const names = new Set<string>();
  const reports = obj.reports.map((r: unknown, i: number): ReportConfig => {
    const where = `reports[${i}]`;
    if (typeof r !== "object" || r === null) fail(`${where} must be an object`);
    const report = r as Record<string, unknown>;
    const name = requireString(report, "name", where);
    if (!/^[A-Za-z][A-Za-z0-9]*$/.test(name)) fail(`${where}.name must be alphanumeric`);
    if (names.has(name)) fail(`${where}.name "${name}" is duplicated`);
    names.add(name);

    if (typeof report.schedule !== "object" || report.schedule === null) {
      fail(`${where}.schedule must be an object`);
    }
    const s = report.schedule as Record<string, unknown>;
    const dayOfWeek = requireString(s, "dayOfWeek", `${where}.schedule`).toUpperCase();
    if (!DAYS.includes(dayOfWeek)) fail(`${where}.schedule.dayOfWeek must be one of ${DAYS.join(", ")}`);
    const time = requireString(s, "time", `${where}.schedule`);
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) fail(`${where}.schedule.time must be HH:MM`);
    const everyWeeks = s.everyWeeks ?? 1;
    if (typeof everyWeeks !== "number" || !Number.isInteger(everyWeeks) || everyWeeks < 1) {
      fail(`${where}.schedule.everyWeeks must be a positive integer`);
    }
    const startDate = requireString(s, "startDate", `${where}.schedule`);
    const start = new Date(`${startDate}T12:00:00Z`);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(startDate) || isNaN(start.getTime())) {
      fail(`${where}.schedule.startDate must be YYYY-MM-DD`);
    }
    if (DAYS[start.getUTCDay()] !== dayOfWeek) {
      fail(`${where}.schedule.startDate ${startDate} is not a ${dayOfWeek}`);
    }

    return {
      name,
      parametersFile: requireString(report, "parametersFile", where),
      schedule: { dayOfWeek, time, everyWeeks, startDate },
    };
  });

  return {
    account,
    region: requireString(obj, "region", "config"),
    vaultBucket: requireString(obj, "vaultBucket", "config"),
    parametersPrefix,
    emailAddress: requireString(obj, "emailAddress", "config"),
    timezone: requireString(obj, "timezone", "config"),
    reports,
  };
}

export function loadConfig(path: string): SerendipityConfig {
  if (!fs.existsSync(path)) {
    throw new Error(`${path} not found. Copy config.example.json to config.json and fill it in.`);
  }
  return parseConfig(JSON.parse(fs.readFileSync(path, "utf-8")));
}
