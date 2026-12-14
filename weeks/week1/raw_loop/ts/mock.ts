import { readdirSync } from "node:fs";
import type Anthropic from "@anthropic-ai/sdk";
import { readFixture } from "./tools.ts";

interface Script {
  case: string;
  event_id: string;
  turns: { text?: string; tool_calls: { name: string; input: unknown }[] }[];
  final: object;
}

export type CreateMessage = (
  params: Anthropic.MessageCreateParamsNonStreaming,
) => Promise<Pick<Anthropic.Message, "content" | "stop_reason">>;

/** Replays the same scripts as the Python mock, so the loop runs without a key. */
export function mockCreate(eventId: string): CreateMessage {
  const folder = new URL("../../../../fixtures/mock_scripts/", import.meta.url);
  const script = readdirSync(folder)
    .map((file) => readFixture<Script>(`mock_scripts/${file}`))
    .find((s) => s.event_id === eventId);
  if (!script) throw new Error(`no mock script for event ${eventId}`);

  return async ({ messages }) => {
    const turn = messages.filter((m) => m.role === "assistant").length;
    const step = script.turns[turn];
    if (!step) {
      const text = JSON.stringify(script.final);
      return { content: [{ type: "text", text, citations: null }], stop_reason: "end_turn" };
    }
    const content = step.tool_calls.map((call, i) => ({
      type: "tool_use" as const,
      id: `toolu_mock_${script.case}_${turn}_${i}`,
      caller: { type: "direct" as const },
      ...call,
    }));
    return { content, stop_reason: "tool_use" };
  };
}
