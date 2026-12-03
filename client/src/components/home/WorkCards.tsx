import { Bot, ListTodo } from "lucide-react";
import { agentsCard, tasksCard, TASK_STATUS_LABEL, type CardResult, type TaskLine, type WorkforceSnapshot } from "../../services/desktopHome";
import { HomeCard, relativeTime, StatusDot } from "./HomeCard";

const tone = (status: string) => (status === "running" ? "blue" : status === "waiting-approval" ? "amber" : status === "blocked" ? "red" : "slate");

function TaskRow({ line, showBot }: { line: TaskLine; showBot: boolean }) {
  return (
    <li className="flex items-start gap-2 rounded-xl bg-slate-50 px-3 py-2">
      <span className="mt-1.5"><StatusDot tone={tone(line.status)} /></span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-ink" title={line.title}>{line.title}</span>
        <span className="block truncate text-xs text-slate-600">
          {line.statusLabel}
          {showBot && ` · ${line.botName ?? "A teammate"}`}
          {line.project && ` · ${line.project}`}
          {` · ${relativeTime(line.updatedAt)}`}
        </span>
        {line.detail && <span className="mt-0.5 block truncate text-xs text-rose-700" title={line.detail}>{line.detail}</span>}
      </span>
    </li>
  );
}

type Shared = { result: CardResult<WorkforceSnapshot> | null; busy: boolean; onRefresh: () => void; onOpen: () => void };

export function AgentsCard({ result, busy, onRefresh, onOpen }: Shared) {
  const card = result ? agentsCard(result) : null;
  return (
    <HomeCard id="agents" title="Running agents" icon={<Bot size={16} aria-hidden="true" />} result={card} busy={busy} onRefresh={onRefresh}
      action={<button type="button" onClick={onOpen} className="btn-ghost text-xs">Activity</button>}>
      {(data) => (
        <>
          <p className="text-xs text-slate-600">
            {data.agentsWorking} teammate{data.agentsWorking === 1 ? "" : "s"} working · {data.stuck.length} need{data.stuck.length === 1 ? "s" : ""} attention
          </p>
          <ul className="mt-2 space-y-1.5">
            {[...data.stuck, ...data.running].slice(0, 5).map((line) => <TaskRow key={line.id} line={line} showBot />)}
          </ul>
          {data.namesMissing && <p className="mt-2 text-xs text-slate-500">Teammate names couldn't be read.</p>}
        </>
      )}
    </HomeCard>
  );
}

export function TasksCard({ result, busy, onRefresh, onOpen }: Shared) {
  const card = result ? tasksCard(result) : null;
  return (
    <HomeCard id="tasks" title="Open tasks" icon={<ListTodo size={16} aria-hidden="true" />} result={card} busy={busy} onRefresh={onRefresh}
      action={<button type="button" onClick={onOpen} className="btn-ghost text-xs">All tasks</button>}>
      {(data) => (
        <>
          <ul className="flex flex-wrap gap-1.5 text-xs" aria-label="Open tasks by status">
            {Object.entries(data.counts).map(([status, count]) => (
              <li key={status} className="rounded-full bg-slate-100 px-2.5 py-1 text-slate-700">{TASK_STATUS_LABEL[status] ?? status}: <span className="font-semibold tabular-nums text-ink">{count}</span></li>
            ))}
          </ul>
          <ul className="mt-2 space-y-1.5">
            {data.open.slice(0, 5).map((line) => <TaskRow key={line.id} line={line} showBot={Boolean(line.botId)} />)}
          </ul>
        </>
      )}
    </HomeCard>
  );
}
