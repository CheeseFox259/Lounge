export type SlashCategory = "对话与派遣" | "项目与交付" | "Home 管理" | "设置与系统";

export type SlashCommand = {
  name: string;
  category: SlashCategory;
  aliases?: readonly string[];
  description: string;
  usage?: string;
  readOnlySafe?: boolean;
};

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  // 对话与派遣
  { name: "/new", category: "对话与派遣", aliases: ["/clear", "/reset"], description: "新建或清空对话", readOnlySafe: true },
  { name: "/switch", category: "对话与派遣", aliases: ["/resume"], description: "切换或恢复对话", readOnlySafe: true },
  { name: "/rename", category: "对话与派遣", aliases: ["/name"], usage: "/rename [名称]", description: "重命名当前对话" },
  { name: "/compact", category: "对话与派遣", usage: "/compact [重点]", description: "压缩总结对话上下文" },
  { name: "/fork", category: "对话与派遣", aliases: ["/clone"], description: "分叉当前对话历史" },
  { name: "/stop", category: "对话与派遣", aliases: ["/abort"], description: "中断当前回复", readOnlySafe: true },
  { name: "/copy", category: "对话与派遣", description: "复制最后一条回复", readOnlySafe: true },
  { name: "/export", category: "对话与派遣", usage: "/export [路径]", description: "导出对话为 Markdown", readOnlySafe: true },
  { name: "/status", category: "对话与派遣", aliases: ["/session", "/context", "/cost", "/usage"], description: "会话与上下文用量", readOnlySafe: true },
  { name: "/dispatch", category: "对话与派遣", description: "后台派遣列表", readOnlySafe: true },
  { name: "/timeline", category: "对话与派遣", description: "时间线派遣", readOnlySafe: true },
  { name: "/approve", category: "对话与派遣", description: "批准最新派遣" },
  { name: "/deny", category: "对话与派遣", description: "拒绝最新派遣" },
  { name: "/auto-approve", category: "对话与派遣", description: "逐项审批策略 (ADR-0004)" },
  { name: "/tools", category: "对话与派遣", description: "任务工具记录", readOnlySafe: true },
  { name: "/codex", category: "对话与派遣", description: "Codex 历史会话", readOnlySafe: true },
  { name: "/queue", category: "对话与派遣", usage: "/queue <内容>", description: "排队下轮消息" },

  // 项目与交付
  { name: "/env", category: "项目与交付", aliases: ["/permissions"], usage: "/env [项目]", description: "项目环境与范围", readOnlySafe: true },
  { name: "/add-repo", category: "项目与交付", description: "关联更多仓库" },
  { name: "/terminal", category: "项目与交付", description: "沙箱 CLI 终端" },
  { name: "/review", category: "项目与交付", usage: "/review [项目]", description: "独立只读审查", readOnlySafe: true },
  { name: "/deliver", category: "项目与交付", description: "交付集成结果" },
  { name: "/cleanup", category: "项目与交付", description: "清理临时工作树" },

  // Home 管理
  { name: "/home", category: "Home 管理", description: "Home 管理台", readOnlySafe: true },
  { name: "/projects", category: "Home 管理", aliases: ["/init"], description: "项目与初始化", readOnlySafe: true },
  { name: "/scan", category: "Home 管理", description: "扫描导入目录", readOnlySafe: true },
  { name: "/add-project", category: "Home 管理", description: "登记单个项目", readOnlySafe: true },
  { name: "/kb", category: "Home 管理", aliases: ["/bookshelf", "/knowledge"], description: "共享知识库", readOnlySafe: true },
  { name: "/presets", category: "Home 管理", aliases: ["/capabilities"], description: "预设与能力", readOnlySafe: true },
  { name: "/approvals", category: "Home 管理", description: "变更审批", readOnlySafe: true },
  { name: "/doctor", category: "Home 管理", aliases: ["/system"], description: "系统诊断", readOnlySafe: true },

  // 设置与系统
  { name: "/settings", category: "设置与系统", aliases: ["/config"], description: "设置中心", readOnlySafe: true },
  { name: "/models", category: "设置与系统", aliases: ["/model"], usage: "/models [模型]", description: "模型设置与切换", readOnlySafe: true },
  { name: "/reload", category: "设置与系统", description: "重载工作区与配置", readOnlySafe: true },
  { name: "/cuckoo", category: "设置与系统", description: "Cuckoo 提醒", readOnlySafe: true },
  { name: "/help", category: "设置与系统", aliases: ["/commands", "/hotkeys", "/?"], description: "命令与快捷键总览", readOnlySafe: true },
  { name: "/quit", category: "设置与系统", aliases: ["/exit"], description: "退出 Lounge", readOnlySafe: true },
];

export function findSlashCommand(raw: string): SlashCommand | undefined {
  const token = raw.toLowerCase();
  return SLASH_COMMANDS.find((entry) => entry.name === token || entry.aliases?.includes(token));
}

export function isReadOnlySlashCommand(canonicalName: string): boolean {
  return Boolean(SLASH_COMMANDS.find((entry) => entry.name === canonicalName)?.readOnlySafe);
}

export function matchSlashCommands(draft: string): readonly SlashCommand[] {
  const trimmed = draft.trimStart();
  if (!trimmed.startsWith("/")) return [];
  const token = trimmed.split(/\s+/, 1)[0]?.toLowerCase() ?? "";
  return SLASH_COMMANDS.filter((command) =>
    command.name.startsWith(token) || command.aliases?.some((alias) => alias.startsWith(token)));
}

export function autocompleteSlashDraft(draft: string, index = 0): string | undefined {
  const trimmed = draft.trimStart();
  if (!trimmed.startsWith("/") || /\s/.test(trimmed)) return undefined;
  const matches = matchSlashCommands(trimmed);
  const picked = matches[index];
  if (!picked) return undefined;
  return picked.usage ? `${picked.name} ` : picked.name;
}

export function parseSlashCommand(text: string): { name: string; invoked: string; argument: string } | undefined {
  const trimmed = text.trim();
  if (!trimmed.startsWith("/")) return undefined;
  const match = /^(\/[a-zA-Z0-9_?-]+)(?:\s+([\s\S]*))?$/.exec(trimmed);
  if (!match) return undefined;
  const raw = match[1]!.toLowerCase();
  const canonical = findSlashCommand(raw)?.name ?? raw;
  return { name: canonical, invoked: raw, argument: (match[2] ?? "").trim() };
}
