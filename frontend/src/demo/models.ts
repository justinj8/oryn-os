/** The model catalog, as a workspace without any provider keys sees it. */
import type { S } from "@/api/client";

export const DEMO_MODELS: S["ModelOut"][] = [
  ["claude-fable-5-2", "anthropic", "Anthropic (Claude)", "Claude Fable 5.2", "8", "40", "Most capable", "ANTHROPIC_API_KEY"],
  ["claude-opus-5-5", "anthropic", "Anthropic (Claude)", "Claude Opus 5.5", "4", "20", "Default", "ANTHROPIC_API_KEY"],
  ["claude-sonnet-5-5", "anthropic", "Anthropic (Claude)", "Claude Sonnet 5.5", "2", "10", "", "ANTHROPIC_API_KEY"],
  ["claude-haiku-5-5", "anthropic", "Anthropic (Claude)", "Claude Haiku 5.5", "0.10", "0.50", "Fastest", "ANTHROPIC_API_KEY"],
  ["gpt-6-astra", "openai", "OpenAI", "GPT-6 Astra", "10", "50", "Most capable", "OPENAI_API_KEY"],
  ["gpt-6.1-sol", "openai", "OpenAI", "GPT-6.1 Sol", "2", "10", "", "OPENAI_API_KEY"],
  ["gpt-6-luna", "openai", "OpenAI", "GPT-6 Luna", "0.10", "0.50", "Fastest", "OPENAI_API_KEY"],
  ["gpt-5.4-mini", "openai", "OpenAI", "GPT-5.4 mini", "0.75", "4.50", "", "OPENAI_API_KEY"],
  ["grok-4.7", "xai", "xAI (Grok)", "Grok 4.7", "2", "6", "Flagship", "XAI_API_KEY"],
  ["grok-4.3", "xai", "xAI (Grok)", "Grok 4.3", "1.25", "2.50", "", "XAI_API_KEY"],
  ["grok-build-0.1", "xai", "xAI (Grok)", "Grok Build 0.1", "1", "2", "Fast agentic", "XAI_API_KEY"],
  ["open/gpt-oss-120b", "open", "Open-weight models", "gpt-oss 120B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/gpt-oss-20b", "open", "Open-weight models", "gpt-oss 20B", "0", "0", "Runs on a laptop", "OPEN_MODELS_BASE_URL"],
  ["open/qwen3.8-27b", "open", "Open-weight models", "Qwen3.8 27B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/deepseek-v4.1-flash", "open", "Open-weight models", "DeepSeek V4.1 Flash", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/gemma-4-31b", "open", "Open-weight models", "Gemma 4 31B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
].map(([id, provider, provider_label, label, inp, out, note, setting]) => ({
  id,
  provider,
  provider_label,
  label,
  context_tokens: 1_000_000,
  input_usd_per_mtok: inp,
  output_usd_per_mtok: out,
  vision: !provider.startsWith("open") || label.startsWith("Qwen") || label.startsWith("Gemma"),
  open_weights: provider === "open",
  note,
  status: "offline",
  setting,
}));

/** Whether the real system would know this model: a listed one, or a newer one whose provider is clear from its name. */
export const knownModel = (id: string) => /^(?:claude-|gpt-|o3|o4|chatgpt-|grok-|open\/.)/.test(id);
