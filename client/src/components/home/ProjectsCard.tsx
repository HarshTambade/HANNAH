import { FolderOpen } from "lucide-react";
import type { CardResult, ProjectsSnapshot } from "../../services/desktopHome";
import { HomeCard, relativeTime } from "./HomeCard";

/** Projects on this device and the chats worked on most recently. Chats open from the chat screen's project list. */
export function ProjectsCard({ result, busy, onRefresh, onOpenChat }: { result: CardResult<ProjectsSnapshot> | null; busy: boolean; onRefresh: () => void; onOpenChat: () => void }) {
  return (
    <HomeCard id="projects" title="Projects and recent work" icon={<FolderOpen size={16} aria-hidden="true" />} result={result} busy={busy} onRefresh={onRefresh}
      action={<button type="button" onClick={onOpenChat} className="btn-ghost text-xs">Chat</button>}>
      {(data) => (
        <>
          <ul className="flex flex-wrap gap-1.5" aria-label="Projects">
            {data.projects.map((project) => (
              <li key={project.id} className="rounded-full bg-[#eef0fb] px-2.5 py-1 text-xs text-[#3a4396]">
                {project.name} <span className="tabular-nums text-slate-600">· {project.chats} chat{project.chats === 1 ? "" : "s"}</span>
              </li>
            ))}
          </ul>
          {data.recent.length ? (
            <>
              <h3 className="mt-3 text-xs font-semibold text-slate-700">Recent work</h3>
              <ul className="mt-1.5 space-y-1.5">
                {data.recent.map((chat) => (
                  <li key={chat.id} className="rounded-xl bg-slate-50 px-3 py-2">
                    <span className="block truncate text-sm text-ink" title={chat.title}>{chat.title}</span>
                    <span className="block truncate text-xs text-slate-600">{chat.projectName} · {relativeTime(chat.updatedAt)}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-[11px] text-slate-500">Open a saved chat from the project list on the chat screen.</p>
            </>
          ) : (
            <p className="mt-3 text-xs text-slate-600">No saved chats in these projects yet.</p>
          )}
        </>
      )}
    </HomeCard>
  );
}
