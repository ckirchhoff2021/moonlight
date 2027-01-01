export interface SlashWorkflowMeta {
  name: string;
  command: string;
  aliases: string[];
  title: string;
  badge: string;
  description: string;
  hint: string;
  colorClass: string;
  readOnly?: boolean;
}

export const SLASH_WORKFLOWS: SlashWorkflowMeta[] = [
  {
    name: 'goal',
    command: '/goal',
    aliases: [],
    title: 'Autonomous Goal Mode',
    badge: 'Goal · Autonomous',
    description: 'Iterate autonomously until every milestone & acceptance test passes',
    hint: 'High turn budget · End-to-end verified execution',
    colorClass: 'bg-emerald-500/15 text-emerald-500 border-emerald-500/30',
  },
  {
    name: 'teamwork',
    command: '/teamwork',
    aliases: ['/swarm'],
    title: 'Multi-Agent Teamwork',
    badge: 'Teamwork · Multi-Agent',
    description: 'Coordinate architect, implementer, and verifier roles or CLI workers',
    hint: 'Multi-role decomposition · Delegation & verification gate',
    colorClass: 'bg-violet-500/15 text-violet-400 border-violet-500/30',
  },
  {
    name: 'plan',
    command: '/plan',
    aliases: [],
    title: 'Structured Planning',
    badge: 'Plan · Read-Only',
    description: 'Inspect the codebase read-only and draft a step-by-step implementation plan',
    hint: 'Read-only turn · Zero file mutations until you approve',
    colorClass: 'bg-sky-500/15 text-sky-400 border-sky-500/30',
    readOnly: true,
  },
  {
    name: 'grill-me',
    command: '/grill-me',
    aliases: ['/grill'],
    title: 'Interactive Design Interview',
    badge: 'Grill Me · Interview',
    description: 'Clarify requirements and resolve architecture decisions via focused questions',
    hint: 'Read-only turn · 2–4 sharp questions with recommended defaults',
    colorClass: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
    readOnly: true,
  },
  {
    name: 'boost',
    command: '/boost',
    aliases: [],
    title: 'Deep Engineering Boost',
    badge: 'Boost · Deep & Verified',
    description: 'Deep audit, multi-perspective design, clean build, and adversarial tests',
    hint: 'High rigor · Audit → Design → Build → Adversarial Verify',
    colorClass: 'bg-fuchsia-500/15 text-fuchsia-400 border-fuchsia-500/30',
  },
  {
    name: 'review',
    command: '/review',
    aliases: [],
    title: 'Code & Diff Review',
    badge: 'Review · Read-Only',
    description: 'Audit uncommitted git diffs or target files and report prioritized findings',
    hint: 'Read-only turn · Severity-ranked review with exact fixes',
    colorClass: 'bg-teal-500/15 text-teal-400 border-teal-500/30',
    readOnly: true,
  },
];

export function matchSlashWorkflow(text: string): {
  workflow: SlashWorkflowMeta;
  rawCommand: string;
  body: string;
} | null {
  const trimmed = text.trim();
  if (!trimmed.startsWith('/')) return null;
  const match = /^(\/[a-zA-Z0-9_-]+)(?:\s+([\s\S]*))?$/.exec(trimmed);
  if (!match) return null;
  const cmd = match[1].toLowerCase();
  const body = (match[2] || '').trim();
  for (const wf of SLASH_WORKFLOWS) {
    if (wf.command === cmd || wf.aliases.includes(cmd)) {
      return { workflow: wf, rawCommand: match[1], body };
    }
  }
  return null;
}
