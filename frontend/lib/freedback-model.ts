export type ModelTask = { title: string; description: string; type: string;
  priority: "low" | "medium" | "high" | "urgent";
  acceptance_criteria: string[]; clarifying_questions: string[] };
export type ModelTranslation = { summary: string; intent: string; confidence: number;
  tasks: ModelTask[]; missing_information: string[]; suggested_client_reply: string };

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
export async function translateWithFreedbackModel(feedback: string, projectContext = "", source = ""): Promise<ModelTranslation> {
  const r = await fetch(`${API_URL}/api/model/translate`, { method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ feedback, project_context: projectContext, source }) });
  if (!r.ok) throw new Error(`Freedback model request failed (${r.status})`);
  return r.json();
}
export async function freedbackModelHealth() {
  const r = await fetch(`${API_URL}/api/model/health`);
  if (!r.ok) return { status: "unavailable" };
  return r.json();
}
