import { readFileSync } from "node:fs";
import type Anthropic from "@anthropic-ai/sdk";

// note: the python core can't be imported here, so these two lookups are written again.
// the data is the same, both languages read the repo's fixtures folder
const FIXTURES = new URL("../../../../fixtures/", import.meta.url);

export function readFixture<T>(path: string): T {
  return JSON.parse(readFileSync(new URL(path, FIXTURES), "utf8")) as T;
}

export interface ToolError {
  error: "shipment_not_found" | "invalid_argument" | "upstream_unavailable";
  message: string;
  retryable: boolean;
}

interface Calendar {
  coverage_start: string;
  coverage_end: string;
  countries: Record<
    string,
    { start: string; end: string; kind: "holiday" | "delay_window"; note: string }[]
  >;
}

export const TOOLS: Anthropic.Tool[] = [
  {
    name: "get_shipment_history",
    description: "Fetch scan history and metadata for a shipment by ID.",
    input_schema: {
      type: "object",
      properties: { shipment_id: { type: "string", pattern: "^SH-[0-9]{4}$" } },
      required: ["shipment_id"],
      additionalProperties: false,
    },
  },
  {
    name: "check_customs_calendar",
    description:
      "Check whether a given country/date falls on a customs holiday or known processing delay window.",
    input_schema: {
      type: "object",
      properties: {
        country_code: { type: "string", pattern: "^[A-Z]{2}$" },
        date: { type: "string", format: "date", description: "ISO 8601 date, YYYY-MM-DD" },
      },
      required: ["country_code", "date"],
      additionalProperties: false,
    },
  },
];

const invalid = (message: string): ToolError => ({
  error: "invalid_argument",
  message,
  retryable: false,
});

interface Shipment {
  shipment_id: string;
  customer_ref?: string;
  sla_hours: number;
  scans: { code: string; timestamp: string }[];
}

function slaDeadline({ scans, sla_hours }: Shipment): string | null {
  const pickups = scans.filter((s) => s.code === "PU").map((s) => Date.parse(s.timestamp));
  if (!pickups.length) return null;
  // note: same format as python, without milliseconds
  return new Date(Math.min(...pickups) + sla_hours * 3_600_000)
    .toISOString()
    .replace(".000Z", "Z");
}

function getShipmentHistory(shipmentId: string): object {
  const shipments = readFixture<Shipment[]>("shipments.json");
  const found = shipments.find((s) => s.shipment_id === shipmentId);
  if (!found) {
    return {
      error: "shipment_not_found",
      message: `No shipment with ID ${shipmentId}. Check the ID or ask for human review.`,
      retryable: false,
    } satisfies ToolError;
  }
  // note: the model never sees the customer reference
  const { customer_ref: _, ...history } = found;
  return { ...history, sla_deadline: slaDeadline(found) };
}

function isIsoDate(date: string): boolean {
  const parsed = new Date(`${date}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === date;
}

function checkCustomsCalendar(countryCode: string, date: string): object {
  if (!isIsoDate(date)) return invalid("date: use YYYY-MM-DD");
  const calendar = readFixture<Calendar>("customs_calendar.json");
  const entries = calendar.countries[countryCode];
  if (!entries) return invalid(`No customs calendar for country ${countryCode}.`);
  // note: ISO dates sort as plain text
  if (date < calendar.coverage_start || date > calendar.coverage_end) {
    return invalid(
      `The calendar only covers ${calendar.coverage_start} to ${calendar.coverage_end}.`,
    );
  }
  const hits = entries.filter((e) => e.start <= date && date <= e.end);
  const notes = hits.length ? hits.map((e) => e.note) : ["No holiday or delay window listed."];
  const day = new Date(`${date}T00:00:00Z`).getUTCDay();
  if (day === 0 || day === 6) {
    notes.push(
      `${day === 0 ? "Sunday" : "Saturday"}: customs may be closed or run reduced hours.`,
    );
  }
  return {
    country_code: countryCode,
    date,
    is_holiday: hits.some((e) => e.kind === "holiday"),
    known_delay_window: hits.some((e) => e.kind === "delay_window"),
    note: notes.map((n) => (n.endsWith(".") ? n : `${n}.`)).join(" "),
  };
}

const ARGUMENTS: Record<string, string[]> = {
  get_shipment_history: ["shipment_id"],
  check_customs_calendar: ["country_code", "date"],
};

export function callTool(name: string, input: unknown): object {
  const expected = Object.hasOwn(ARGUMENTS, name) ? ARGUMENTS[name] : undefined;
  if (!expected) return invalid(`Unknown tool '${name}'.`);
  const args = (input ?? {}) as Record<string, unknown>;
  const values = expected.map((key) => args[key]);
  if (
    Object.keys(args).length !== expected.length ||
    !values.every((value) => typeof value === "string")
  ) {
    return invalid(`${name} takes these text arguments: ${expected.join(", ")}.`);
  }
  const [first = "", second = ""] = values;
  return name === "get_shipment_history"
    ? getShipmentHistory(first)
    : checkCustomsCalendar(first, second);
}
