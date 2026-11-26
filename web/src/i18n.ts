import type {
  AgentModelOption,
  Attention,
  ProjectType,
  BoardPayload,
  Build,
  Task,
  TaskStatus,
  WaitReason,
  Workspace,
} from "./types";

export type Tone = "neutral" | "indigo" | "sky" | "emerald" | "amber" | "rose";

/** Short user-facing strings shared by several components. */
export const T = {
  appName: "Agent Swarm",
  // Navigation
  navInbox: "Cần bạn",
  navBoard: "Bảng",
  navTeam: "Đội AI",
  navProjects: "Dự án",
  navArchive: "Lưu trữ",
  navSetup: "Bắt đầu",
  // Getting started (first run)
  setupTitle: "Bắt đầu với Agent Swarm",
  setupSubtitle: "Ba bước để giao việc đầu tiên cho đội AI. Mở lại trang này bất cứ lúc nào từ menu ⋯ ở góc trên bên phải.",
  setupStepTools: "1. Công cụ cần có",
  setupStepToolsHint: "Cài các công cụ còn thiếu rồi bấm Kiểm tra lại.",
  setupRecheck: "Kiểm tra lại",
  setupInstall: "Cài đặt",
  setupStepAgents: "2. Agent AI",
  setupStepAgentsHint: "Chọn các agent đã cài và đăng nhập trên máy này. Orca sẽ chạy chúng.",
  setupAddAgent: "Thêm",
  setupAdded: "Đã thêm",
  setupNotInstalled: "Chưa cài",
  setupAgentAdded: (name: string) => `Đã thêm ${name}`,
  setupCrossVendor: "Nên thêm agent của ít nhất 2 hãng khác nhau: AI review code phải khác hãng với AI viết code.",
  setupCrossVendorOk: "Đã có agent của 2 hãng trở lên, AI có thể review chéo.",
  setupStepProjects: "3. Dự án",
  setupStepProjectsHint: "Thêm repo vào Orca trước, rồi nhập vào đây từ trang Dự án.",
  setupProjectCount: (n: number) => (n ? `Đã có ${n} dự án.` : "Chưa có dự án nào."),
  setupGoProjects: "Thêm dự án",
  setupStudio: "Preset của studio",
  setupStudioHint: "Nếu team gửi bạn file studio.yaml, chọn nó để dùng các mặc định chung (GitLab host, CI).",
  setupStudioPick: "Chọn studio.yaml",
  setupStudioLoaded: (name: string) => `Đang dùng preset: ${name}`,
  setupStudioSaved: "Đã lưu preset của studio",
  setupDone: "Xong! Giao việc đầu tiên",
  setupLater: "Để sau",
  setupChecking: "Đang kiểm tra...",
  loading: "Đang kết nối tới Agent Swarm...",
  // Data layer
  errTimeout: "Máy chủ không phản hồi",
  errNetwork: "Không kết nối được máy chủ",
  connLost: (secs: number) => `Mất kết nối · thử lại sau ${secs}s`,
  connLostNow: "Mất kết nối · đang thử lại...",
  // Status strip
  autoOn: "Tự động chạy",
  autoOff: "Tự động: tắt",
  paused: "Tạm dừng",
  agentsRunning: (n: number) => (n > 0 ? `${n} agent đang chạy` : "Không có agent chạy"),
  checking: "Đang kiểm tra",
  alerts: (n: number) => `${n} cảnh báo`,
  alertsTitle: "Cảnh báo hệ thống",
  alertHide: "Ẩn",
  noAlerts: "Không có cảnh báo nào.",
  systemMenu: "Hệ thống",
  menuPause: "Tạm dừng",
  menuResume: "Tiếp tục",
  menuPauseHint: "Không giao thêm việc mới cho AI",
  menuAuto: "Tự động chạy",
  menuAutoHint: "Tự giao việc và kiểm tra tiến độ định kỳ",
  menuRunNow: "Chạy kiểm tra ngay",
  menuRunNowHint: "Thu kết quả, kiểm tra CI và giao việc đang chờ",
  menuRunning: "Đang kiểm tra...",
  menuNotify: "Thông báo khi cần bạn",
  menuNotifyDenied: "Trình duyệt đã chặn thông báo",
  menuNotifyUnsupported: "Trình duyệt không hỗ trợ thông báo",
  menuTheme: "Giao diện tối",
  menuSetup: "Hướng dẫn bắt đầu",
  menuCheckUpdate: "Kiểm tra bản mới",
  menuVersion: (v: string) => `Đang dùng bản ${v}`,
  updateAvailable: (v: string) => `Bản mới ${v}`,
  updateDownloading: (pct: number) => `Đang tải bản mới ${pct}%`,
  updateInstalling: "Đang cài bản mới...",
  updateConfirm: (v: string) =>
    `Cập nhật lên bản ${v}?

Agent Swarm sẽ tải bản mới, tự đóng, cài đặt rồi mở lại (khoảng 1 phút). Các agent đang chạy trong Orca không bị dừng.`,
  updateStarted: "Đang tải bản cập nhật. Agent Swarm sẽ tự mở lại sau khi cài xong.",
  updateNone: (v: string) => `Bạn đang dùng bản mới nhất (${v}).`,
  updateFound: (v: string) => `Có bản mới ${v}.`,
  updateOpenRelease: "Xem trang tải về",
  menuSetupHint: "Kiểm tra công cụ, thêm agent và dự án",
  toastPaused: "Đã tạm dừng",
  toastResumed: "Đã tiếp tục",
  toastAutoOn: "Đã bật Tự động chạy",
  toastAutoOff: "Đã tắt Tự động chạy",
  toastRunStarted: "Đang kiểm tra và giao việc...",
  toastRunAlready: "Đang kiểm tra rồi, vui lòng đợi",
  error: (msg: string) => `Lỗi: ${msg}`,
  // Inbox
  inboxTitle: "Cần bạn",
  inboxSubtitle: (n: number) => (n > 0 ? `${n} việc chờ bạn` : "AI đang tự làm, bạn chưa cần làm gì"),
  inboxEmpty: "Không có việc nào cần bạn",
  inboxEmptyHint: "Giao việc mới ở ô trên, AI sẽ tự làm và chỉ gọi bạn khi cần.",
  openDetail: "Mở chi tiết",
  inboxAgent: "Agent",
  inboxHqNote: "Agent Swarm",
  inboxFinalReport: "báo cáo cuối",
  inboxReload: "Tải lại tin nhắn của agent",
  inboxNoMessage: "Agent chưa nhắn gì. Mở chi tiết để xem.",
  inboxOpenChat: "Mở chat",
  orcaMobileOpened: (workspace: string) => `Đã mở Orca. Chọn máy, rồi workspace ${workspace} để trả lời agent.`,
  inboxDetail: "Chi tiết",
  tabResult: "Kết quả AI",
  propMachine: "Máy",
  hqExplains: "Agent Swarm giải thích",
  showMore: "Xem thêm",
  showLess: "Thu gọn",
  moreActions: "Thao tác khác",
  send: "Gửi",
  cancel: "Hủy",
  textRequired: "Nhập nội dung (bắt buộc)...",
  textOptional: "Ghi thêm cho AI (không bắt buộc)...",
  addNote: "+ Thêm ghi chú cho AI",
  sessionOpened: "Đã mở chat của agent trong Orca trên máy tính. Trả lời ở đó, AI sẽ tự làm tiếp.",
  answerInOrca: "Trả lời trong Orca, không trả lời ở đây.",
  technicalDetail: "Chi tiết kỹ thuật (dành cho người đọc code)",
  recommendLabel: "Nên làm",
  decisionLabel: "Bạn cần quyết định",
  openProblemsLabel: "Vấn đề còn lại",
  checklistLabel: "Bạn nên tự thử trong game",
  otherChoices: "Các lựa chọn khác",
  riskLabel: { low: "Rủi ro thấp", medium: "Rủi ro vừa", high: "Rủi ro cao" } as Record<string, string>,
  questionMulti: "Chọn một hoặc nhiều",
  resolved: (label: string, taskId: string) => `${label}: ${taskId}`,
  imagesLoading: "Đang tải ảnh...",
  imagePickLine: (group: string, picks: string) => `- ${group}: chọn ${picks}`,
  // Quick add
  quickPlaceholder: "Giao việc mới…",
  quickProjects: "Dự án",
  quickNoProjects: "Chưa có dự án nào. Thêm dự án ở mục Dự án.",
  quickDescription: "Mô tả thêm (không bắt buộc)...",
  quickAdvanced: "Nâng cao",
  quickWorkflow: "Quy trình",
  quickWorkflowAuto: "Tự chọn",
  quickBaseBranch: "Nhánh gốc",
  quickPriority: "Độ ưu tiên",
  quickDepends: "Chờ việc khác xong trước",
  quickBacklog: "Để ở Backlog (chưa chạy)",
  quickSubmit: "Giao việc",
  quickSubmitting: "Đang giao...",
  quickCollapse: "Thu gọn",
  quickNeedProject: "Chọn ít nhất một dự án",
  quickCreated: (n: number) => `Đã giao ${n} việc`,
  // Board
  boardTitle: "Bảng việc",
  searchPlaceholder: "Tìm tên việc hoặc mã...",
  allProjects: "Tất cả dự án",
  laneEmpty: "Không có việc nào",
  laneTodo: "Sẵn sàng chạy",
  laneBacklog: "Backlog",
  doneMore: (n: number) => `Xem thêm (${n})`,
  dropNotAllowed: "Thẻ này do AI xử lý; mở thẻ để thao tác",
  confirmMerge: (mr: number | null, taskId: string) =>
    mr ? `Merge MR !${mr}?` : `Hoàn thành ${taskId}?`,
  moved: (taskId: string, label: string) => `Đã chuyển ${taskId} sang ${label}`,
  waitingDeps: (ids: string) => `Chờ ${ids} xong`,
  runningFor: (text: string) => `chạy ${text}`,
  // Drawer
  tabOverview: "Tổng quan",
  tabPlan: "Kế hoạch",
  tabHistory: "Lịch sử",
  tabSettings: "Cài đặt",
  close: "Đóng",
  loadingDetail: "Đang tải chi tiết...",
  stopAgent: "Dừng agent",
  confirmStop: (taskId: string) => `Dừng agent đang chạy cho ${taskId}?`,
  stopped: (taskId: string) => `Đã dừng agent của ${taskId}`,
  openMr: (mr: number | null) => (mr ? `MR !${mr}` : "MR"),
  discardConfirm: "Bỏ nội dung đang nhập?",
  propProject: "Dự án",
  propBranch: "Nhánh",
  propPair: "Cặp AI chéo hãng",
  propCi: "CI",
  description: "Mô tả yêu cầu",
  noSpec: "Chưa có đặc tả.",
  noPlan: "Chưa có kế hoạch.",
  spec: "Đặc tả",
  plan: "Kế hoạch",
  historyEmpty: "Chưa có hoạt động nào.",
  you: "Bạn",
  depsWaiting: (n: number) => `Đang chờ ${n} việc trước xong (đã merge)`,
  depsDone: "Các việc cần xong trước đã xong",
  // Settings tab
  setTitle: "Tiêu đề",
  setDescription: "Mô tả",
  setWorkflow: "Quy trình",
  setBaseBranch: "Nhánh gốc",
  setBaseBranchLocked: (b: string) => `Đã tạo nhánh ${b}, không đổi nhánh gốc được.`,
  setPriority: "Độ ưu tiên",
  setDepends: "Chờ việc khác xong trước",
  setAllowedPaths: "Cho phép sửa thư mục được bảo vệ",
  setAllowedPathsHint: "Chỉ áp dụng cho việc này. File bí mật (keystore, .env…) luôn bị chặn.",
  setAllowedPathsPlaceholder: "Mỗi dòng một đường dẫn, tính từ gốc repo",
  setOverrides: "Chọn AI riêng cho việc này",
  setSave: "Lưu thay đổi",
  setSaving: "Đang lưu...",
  setSaved: (taskId: string) => `Đã lưu ${taskId}`,
  setNoChanges: "Chưa có thay đổi",
  dangerZone: "Thao tác khác",
  restart: "Làm lại từ đầu",
  restartHint: "Bỏ kết quả cũ, AI làm lại từ bước đầu tiên.",
  confirmRestart: (taskId: string) =>
    `Làm lại ${taskId} từ đầu? Kết quả và nhánh hiện tại sẽ bị bỏ.`,
  restarted: (taskId: string) => `Đã cho ${taskId} làm lại từ đầu`,
  deleteTask: "Xóa task",
  confirmDelete: (taskId: string) => `Xóa ${taskId}? Không thể hoàn tác.`,
  deleted: (taskId: string) => `Đã xóa ${taskId}`,
  // Team / projects editors
  confirmDeleteRole: (id: string) => `Xóa vai trò ${id}?`,
  confirmDeleteProvider: (name: string) => `Gỡ ${name} khỏi đội AI?`,
  // Notifications
  notifyTitle: (taskId: string) => `Cần bạn: ${taskId}`,
  notifyOn: "Đã bật thông báo",
  notifyOff: "Đã tắt thông báo",
  notifyDenied: "Trình duyệt chưa cho phép thông báo",
  newAttention: (taskId: string, title: string) => `Cần bạn: ${taskId} · ${title}`,
  // Workspaces
  workspaceTabs: "Khu làm việc",
  // Testing lane (Unity)
  testOnUnity: "Trên Unity",
  testBuildTitle: (label: string) => `Bản build ${label}`,
  makeBuild: "Tạo bản build",
  makingBuild: "Đang gửi...",
  pullCode: "Kéo code mới về",
  pulling: "Đang kéo code...",
  buildBusyBy: (project: string) => `Đang build ${project}, chờ bản đó xong`,
  buildRunning: (project: string, elapsed: string) => `Đang build ${project}… (${elapsed})`,
  buildFailed: "Build lỗi",
  buildFailedNoError: "Build không thành công.",
  buildHide: "Ẩn",
  buildStarted: (project: string) => `Đã bắt đầu build ${project}`,
  pullStarted: (project: string) => `Đang kéo code mới về ${project}`,
  confirmBuild: "Chốt bản build",
  viewLog: "Xem log",
  dirtyBadge: "Có sửa tay",
  dirtyTitle: (files: string[]) =>
    `Lúc build, thư mục project có file sửa tay chưa commit:\n${files.join("\n")}`,
  buildEmpty: "Bản build này không có việc nào cần test",
  testOk: "Ổn",
  testFailed: "Lỗi",
  reportBug: "Báo lỗi",
  bugPlaceholder: "Lỗi gì? Mô tả ngắn bằng lời thường (bắt buộc)...",
  bugSend: "Gửi cho AI sửa",
  testOkDone: (taskId: string) => `${taskId}: Hoàn tất`,
  bugSent: (taskId: string) => `${taskId}: đã gửi lỗi cho AI sửa`,
  testingDrawerHint: "Code đã merge. Test xong, bấm Ổn hoặc Lỗi trên thẻ ở cột Đang test của bảng.",
  confirmCompleteMerged: (taskId: string) => `Đánh dấu ${taskId} Hoàn tất mà không test thêm?`,
  // Build confirm sheet
  confirmSheetTitle: (label: string) => `Chốt bản build ${label}`,
  confirmSheetHint: "Bỏ dấu ở việc bị lỗi và ghi một dòng mô tả lỗi. Việc lỗi sẽ quay lại cho AI sửa.",
  confirmSheetEmpty: "Bản build này không còn việc nào chờ chốt. Chốt để đóng bản build.",
  confirmFailedPlaceholder: "Lỗi gì? (bắt buộc)",
  confirmNeedText: (n: number) => `Còn ${n} việc lỗi chưa có mô tả`,
  confirmSubmit: (ok: number, failed: number) =>
    failed > 0 ? `Chốt: ${ok} ổn, ${failed} lỗi` : `Chốt: ${ok} việc ổn`,
  confirmSubmitEmpty: "Đóng bản build",
  confirmSubmitting: "Đang chốt...",
  confirmDone: (done: number, reopened: number) =>
    reopened > 0
      ? `Đã chốt: ${done} việc hoàn tất, ${reopened} việc gửi lại AI`
      : `Đã chốt: ${done} việc hoàn tất`,
  // Build log sheet
  logTitle: (label: string) => `Log bản build ${label}`,
  logLoading: "Đang tải log...",
  logEmpty: "Chưa có log.",
  logReload: "Tải lại",
  // Done lane and archive
  archive: "Lưu trữ",
  archiveAll: "Lưu trữ tất cả",
  confirmArchiveAll: (n: number, scope: string) => `Lưu trữ ${n} việc đã hoàn tất của ${scope}?`,
  archived: (n: number) => `Đã lưu trữ ${n} việc`,
  buildVersion: (v: string) => `Bản ${v}`,
  archiveTitle: "Lưu trữ",
  archiveSubtitle: "Việc đã hoàn tất và được cất khỏi bảng",
  archiveSearch: "Tìm tên việc, mã, dự án hoặc bản build...",
  archiveAllWorkspaces: "Tất cả",
  archiveEmpty: "Chưa có việc nào trong lưu trữ",
  archiveNoMatch: "Không có việc nào khớp",
  archivedAt: (when: string) => `Lưu trữ ${when}`,
  restore: "Đưa về bảng",
  restored: (taskId: string) => `Đã đưa ${taskId} về bảng`,
  archiveLoading: "Đang tải...",
  // Common
  add: "Thêm",
  edit: "Sửa",
  remove: "Xóa",
  copy: "Sao chép",
  reload: "Tải lại",
  seeAll: "Xem tất cả",
  copyFailed: "Không sao chép được",
  // Projects page
  sectionProjects: (n: number) => `Dự án (${n})`,
  sectionMachines: (n: number) => `Máy (${n})`,
  sectionSystem: "Hệ thống",
  projectImport: "Thêm từ Orca",
  projectAdded: (name: string) => `Đã thêm ${name}`,
  projectConnected: "Đã kết nối",
  countWaiting: (n: number) => `${n} cần bạn`,
  countWorking: (n: number) => `${n} AI đang làm`,
  countTesting: (n: number) => `${n} đang test`,
  countIdle: "Không có việc",
  projectsBack: "Tất cả dự án",
  projectMissing: "Dự án này không còn trong cấu hình.",
  projectBaseBranchShort: "nhánh gốc",
  projectLatestBuild: "build mới nhất",
  projectTabOverview: "Tổng quan",
  projectTabBuilds: "Build & changelog",
  projectTabChangelog: "Changelog",
  projectTabSettings: "Cài đặt",
  statWaiting: "Cần bạn",
  statActive: "AI đang làm",
  statTesting: "Đang test",
  statMergedWeek: "Đã merge 7 ngày",
  projectNoLiveTasks: "Dự án đang không có việc nào.",
  recentChanges: "Thay đổi gần đây",
  changeKind: { feature: "Tính năng", fix: "Sửa lỗi", sdk: "SDK" } as Record<string, string>,
  changeKindPlural: { feature: "Tính năng mới", fix: "Sửa lỗi", sdk: "SDK / thư viện" } as Record<string, string>,
  copyChangelog: "Sao chép changelog",
  changelogCopied: "Đã sao chép changelog",
  buildsHint: "Mỗi bản build gồm các task đã merge và được test trong bản đó.",
  changelogHint: "Các task đã merge, theo ngày.",
  buildNew: "Build bản mới",
  buildBusy: "Đang build…",
  buildNoTasks: "Bản build này chưa gắn task nào.",
  buildConfirmed: "Đã xác nhận",
  buildStatus: { running: "Đang build", succeeded: "Build xong, chờ test", failed: "Build lỗi" } as Record<string, string>,
  buildTone: { running: "tone-indigo", succeeded: "tone-sky", failed: "tone-rose" } as Record<string, string>,
  unbuiltTitle: "Chưa vào build",
  unbuiltHint: "Đã merge, sẽ có trong bản build tới.",
  unknownDay: "Không rõ ngày",
  noChangesYet: "Chưa có task nào được merge.",
  openGitlab: "Mở dự án trên GitLab",
  projectTypeField: "Loại dự án",
  projectNameField: "Tên hiển thị",
  projectBaseBranchField: "Nhánh gốc mặc định",
  projectUnityRootField: "Thư mục Unity",
  projectPrefixField: "Tiền tố nhánh AI",
  projectPrefixQuick: "Chọn nhanh",
  projectCiField: "GitLab CI",
  projectCiBranchField: "Nhánh kích hoạt build CI (tùy chọn)",
  projectPathField: "Thư mục trên máy chính",
  projectSave: "Lưu",
  projectSaved: (name: string) => `Đã lưu ${name}`,
  projectChecksTitle: "Kiểm tra repo",
  projectCheckMeta: "Kiểm tra .meta",
  projectCheckSecurity: "Kiểm tra bảo mật",
  projectRescan: "Quét lại Unity",
  projectRescanned: "Đã quét lại, bấm Lưu để giữ",
  projectGuardOk: (n: number, unity: boolean) =>
    unity ? `Ổn: ${n.toLocaleString("vi-VN")} tài nguyên, 0 lỗi` : `Ổn: ${n.toLocaleString("vi-VN")} file, 0 vi phạm`,
  projectGuardBad: (n: number, unity: boolean) => `${n} lỗi ${unity ? ".meta" : "bảo mật"}`,
  // Project icon
  iconTitle: "Icon dự án",
  iconSource: (source: string) =>
    ({ custom: "Ảnh bạn tải lên", emoji: "Emoji", auto: "Icon của game", none: "Chưa có icon" })[source] || source,
  iconFromGame: "Ảnh",
  iconUseGame: "Dùng icon của game",
  iconUpload: "Tải ảnh lên",
  iconEmoji: "Hoặc chọn emoji",
  iconColor: "Màu nền",
  iconNoColor: "Không màu",
  iconSaved: "Đã đổi icon",
  iconReadFailed: "Không đọc được ảnh",
  // System
  phoneTitle: "Mở trên điện thoại qua Tailscale",
  phoneHint: "Mở bằng Safari/Chrome, rồi Thêm vào màn hình chính.",
  phoneCopied: "Đã sao chép đường dẫn",
  phoneMissing: "Chưa cấu hình Tailscale Serve",
  loopTitle: "Số lượt agent",
  loopImplement: "Lượt viết code",
  loopCiFix: "Lượt sửa CI",
  loopReview: "Vòng review chéo",
  // Machines
  machinesHint: "Task viết code chạy trên máy thợ; máy chính chỉ lên kế hoạch.",
  machineAdd: "Thêm máy",
  machineAddTitle: "Thêm máy thợ",
  machineUseTitle: (name: string) => `Dùng ${name} làm máy thợ`,
  machineUse: "Dùng máy này",
  machinePairing: "Đang ghép…",
  machineAdded: (name: string) => `Đã thêm máy ${name}. Bấm “Kiểm tra dự án” để clone dự án còn thiếu.`,
  machineStepCheck: "Trên máy thợ, chạy script kiểm tra (trong thư mục scripts của Agent Swarm):",
  machineStepServe: "Mở Orca và để chạy dạng server:",
  machineStepPair: "In mã ghép rồi dán vào ô bên dưới:",
  machineNameField: "Tên máy (không dấu)",
  machineDisplayField: "Tên hiển thị",
  machinePairField: "Mã ghép",
  machinePairHint: "Mã ghép là quyền truy cập máy thợ: không gửi qua chat.",
  machineAgentsField: "Agent đã cài và đăng nhập trên máy",
  machineMaxRunningField: "Agent chạy cùng lúc",
  machineMaxRunningHint: "Mỗi Unity cần 7-9 GB RAM: 32 GB chạy được 3.",
  machineMaxWorktreesField: "Worktree tối đa",
  machineMaxWorktreesHint: "Mỗi worktree Unity khoảng 8 GB ổ đĩa.",
  machineNoLimit: "Không giới hạn",
  machineUnusedTitle: "Đã ghép trong Orca nhưng chưa dùng:",
  machineDisabled: "Đã tạm dừng",
  machineOnline: "Đang kết nối",
  machineOfflineSince: (t: string) => `Mất kết nối từ ${t}`,
  machineOfflineNow: (name: string) => `${name} đang mất kết nối`,
  machineLocalNote: "máy này",
  machineRunning: "Agent:",
  machineWorktrees: "Worktree:",
  machineAgents: "CLI:",
  machineNoWorktrees: "Không nhận task viết code.",
  machineSaved: "Đã lưu máy",
  machineCheckProjects: "Kiểm tra dự án",
  machineChecking: "Đang kiểm tra…",
  machineHasProject: "Đã có",
  machineLacksProject: "Chưa có",
  machinePause: "Tạm dừng",
  machineResume: "Chạy lại",
  machineRemoveConfirm: (name: string) => `Xóa ${name} khỏi Agent Swarm và bỏ ghép trong Orca?`,
  machineRemoved: "Đã xóa máy",
  cloneDestination: "Thư mục trên máy thợ",
  cloneMissing: (n: number) => `Clone ${n} dự án còn thiếu`,
  cloneStarted: "Bắt đầu clone; mỗi dự án Unity mất 10-30 phút",
  cloneStatus: { running: "Đang clone…", done: "Clone xong", failed: "Clone lỗi" } as Record<string, string>,
};

export interface StatusMeta {
  label: string;
  shortLabel: string;
  tone: Tone;
}

export const STATUS_META: Record<TaskStatus, StatusMeta> = {
  backlog: { label: "Backlog", shortLabel: "Backlog", tone: "neutral" },
  todo: { label: "Sẵn sàng", shortLabel: "Sẵn sàng", tone: "sky" },
  planning: { label: "Lập kế hoạch", shortLabel: "Kế hoạch", tone: "indigo" },
  need_input: { label: "Cần trả lời", shortLabel: "Cần trả lời", tone: "amber" },
  in_progress: { label: "Đang viết code", shortLabel: "Đang code", tone: "indigo" },
  ci_running: { label: "Chờ CI", shortLabel: "Chờ CI", tone: "sky" },
  ai_cross_review: { label: "AI review", shortLabel: "AI review", tone: "indigo" },
  ready_for_human: { label: "Chờ bạn duyệt", shortLabel: "Chờ duyệt", tone: "emerald" },
  changes_requested: { label: "Sửa theo góp ý", shortLabel: "Sửa góp ý", tone: "amber" },
  blocked: { label: "Đã dừng", shortLabel: "Đã dừng", tone: "rose" },
  unity_test: { label: "Test trên Unity", shortLabel: "Test Unity", tone: "sky" },
  in_build: { label: "Test bản build", shortLabel: "Test build", tone: "sky" },
  done: { label: "Hoàn tất", shortLabel: "Hoàn tất", tone: "emerald" },
};

/** The task's code is merged (dependent tasks can build on it). */
export function isMerged(status: TaskStatus): boolean {
  return status === "unity_test" || status === "in_build" || status === "done";
}

/** Merged and still being tested by the person (Unity workspace). */
export function isTesting(status: TaskStatus): boolean {
  return status === "unity_test" || status === "in_build";
}

export type LaneId = "queued" | "working" | "attention" | "testing" | "done";

export interface Lane {
  id: LaneId;
  label: string;
  tone: Tone;
  statuses: TaskStatus[];
}

export const LANES: Lane[] = [
  { id: "queued", label: "Chờ làm", tone: "neutral", statuses: ["backlog", "todo"] },
  {
    id: "working",
    label: "AI đang làm",
    tone: "indigo",
    statuses: ["planning", "in_progress", "ci_running", "ai_cross_review", "changes_requested"],
  },
  {
    id: "attention",
    label: "Cần bạn",
    tone: "amber",
    statuses: ["need_input", "blocked", "ready_for_human"],
  },
  { id: "testing", label: "Đang test", tone: "sky", statuses: ["unity_test", "in_build"] },
  { id: "done", label: "Hoàn tất", tone: "emerald", statuses: ["done"] },
];

/** Lanes of a workspace: only Unity tasks are tested after the merge. */
export function lanesFor(workspace: Workspace): Lane[] {
  return workspace === "unity" ? LANES : LANES.filter((l) => l.id !== "testing");
}

/** Lane of a task. A task that waits on the person always goes to "Cần bạn". */
export function laneOf(task: Pick<Task, "status">, attention?: Attention): LaneId {
  if (task.status === "done") return "done";
  if (isTesting(task.status)) return "testing";
  if (attention) return "attention";
  return LANES.find((l) => l.statuses.includes(task.status))?.id || "working";
}

export function laneLabel(id: LaneId): string {
  return LANES.find((l) => l.id === id)?.label || id;
}

/** One short line that says what is happening to a task right now. */
export function stageLabel(
  task: Pick<
    Task,
    "id" | "status" | "active_run_id" | "active_role" | "review_rounds" | "updated_at"
  >,
  attention: Attention | undefined,
  reasons: Record<string, WaitReason> | undefined,
  unmetDeps: string[] = [],
  providers?: Record<string, { display_name?: string }>
): string {
  if (attention) return attention.title;
  if (task.status === "done") return "Hoàn tất";
  if (task.status === "unity_test") return "Chờ bạn test trên Unity";
  if (task.status === "in_build") return "Chờ bạn test bản build";
  if (task.status === "backlog") return "Backlog";
  if (task.status === "ci_running") return "Chờ CI";
  if (task.active_run_id) {
    switch (task.status) {
      case "planning":
        return "Đang lập kế hoạch";
      case "in_progress":
        return task.active_role === "ci_fixer" ? "Đang sửa lỗi CI" : "Đang viết code";
      case "ai_cross_review":
        return `AI đang review (vòng ${task.review_rounds + 1})`;
      case "changes_requested":
        return "Đang sửa theo góp ý";
      default:
        return task.active_role ? roleLabel(task.active_role) : "Đang chạy";
    }
  }
  if (unmetDeps.length > 0) return T.waitingDeps(unmetDeps.join(", "));
  const wait = waitReasonInfo(task, reasons, providers);
  if (wait) return `Xếp hàng: ${wait.short}`;
  if (task.status === "todo") return "Chờ bắt đầu";
  return "Xếp hàng";
}

/** "5 phút", "1 giờ 20 phút" from an ISO start time to now. */
export function durationSince(iso: string | null | undefined, now: number): string {
  if (!iso) return "";
  const start = Date.parse(iso);
  if (Number.isNaN(start)) return "";
  const mins = Math.max(0, Math.floor((now - start) / 60000));
  if (mins < 1) return "dưới 1 phút";
  if (mins < 60) return `${mins} phút`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h} giờ ${m} phút` : `${h} giờ`;
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    day: "2-digit",
    month: "2-digit",
  });
}

export const WORKFLOW_LABELS: Record<string, string> = {
  "bugfix-fast": "Sửa lỗi nhanh",
  "feature-mechanic": "Tính năng mới",
  "sdk-upgrade": "Nâng cấp SDK / Thư viện",
  "solo-game-epic": "Làm game độc lập",
};

export function inferProjectType(proj?: {
  project_type?: string;
  unity_root?: string;
  unity_version?: string;
}): ProjectType {
  if (
    proj?.project_type === "unity" ||
    proj?.project_type === "web" ||
    proj?.project_type === "app" ||
    proj?.project_type === "general"
  ) {
    return proj.project_type;
  }
  if (proj?.unity_root || proj?.unity_version) {
    return "unity";
  }
  return "general";
}

export function projectTypeLabel(type?: string): string {
  switch (type) {
    case "unity":
      return "Unity Game";
    case "web":
      return "Web";
    case "app":
      return "App";
    default:
      return "Phần mềm";
  }
}

export const WORKSPACES: Array<{ id: Workspace; label: string }> = [
  { id: "unity", label: "Unity" },
  { id: "web", label: "Web" },
  { id: "app", label: "App" },
];

export function workspaceLabel(ws: Workspace): string {
  return WORKSPACES.find((w) => w.id === ws)?.label || ws;
}

/** Workspace of a project, from the server or (older servers) from its project type. */
export function workspaceOf(slug: string, board: Pick<BoardPayload, "workspaces" | "projects">): Workspace {
  const ws = board.workspaces?.[slug];
  if (ws) return ws;
  const type = inferProjectType(board.projects[slug]);
  return type === "unity" ? "unity" : type === "app" ? "app" : "web";
}

/** The build's version ("1.0.21 (121)"), or its id when Unity gave none. */
export function buildLabel(build: Pick<Build, "id" | "version">): string {
  return build.version || build.id;
}

/** Clock time "14:30", with the date when it is not today. */
export function shortTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const time = d.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return time;
  return `${time} ${d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit" })}`;
}

export function workflowLabel(id: string): string {
  return WORKFLOW_LABELS[id] || id;
}

export const ROLE_LABELS: Record<string, string> = {
  researcher: "Nghiên cứu SDK & Mã nguồn",
  planner: "Kiến trúc sư & Lập kế hoạch",
  implementer: "Lập trình viên chính",
  ci_fixer: "Tự động sửa lỗi CI",
  reviewer: "Kiểm định chéo khác hãng",
  solo_director: "Đạo diễn game độc lập",
};

export function roleLabel(id: string, fallbackTitle?: string): string {
  return ROLE_LABELS[id] || fallbackTitle || id;
}

export function providerLabel(
  id: string | null | undefined,
  providers?: Record<string, { display_name?: string }>
): string {
  if (!id) return "—";
  return providers?.[id]?.display_name || id;
}

export function ciModeLabel(mode?: string): string {
  if (mode === "branch_only") return "CI theo nhánh";
  if (mode === "mr_pipeline") return "CI theo MR";
  if (mode === "none") return "Không dùng CI";
  return mode || "CI theo MR";
}

export function ciStatusLabel(status?: string | null): string {
  switch (status) {
    case "success":
      return "CI xanh";
    case "failed":
      return "CI lỗi";
    case "running":
    case "pending":
    case "awaiting_pipeline":
      return "Đang CI";
    case "skipped_branch_policy":
      return "Bỏ qua CI MR";
    default:
      return status || "Chưa chạy";
  }
}

export function runStatusLabel(status: string): string {
  switch (status) {
    case "running":
      return "Đang chạy";
    case "completed":
      return "Hoàn tất";
    case "guard_failed":
      return "Vướng kiểm tra";
    case "blocked":
      return "Bị chặn";
    case "stopped":
      return "Đã dừng";
    case "timeout":
      return "Hết giờ";
    case "failed":
      return "Thất bại";
    default:
      return status;
  }
}

const QUEUED_STATUSES: TaskStatus[] = [
  "todo",
  "planning",
  "in_progress",
  "changes_requested",
  "ai_cross_review",
];

export interface WaitReasonInfo {
  short: string;
  long: string;
}

/**
 * Explain why a queued task was not dispatched in the latest check.
 * Returns null when the task is running, not queued, or only waits on
 * dependencies (the card already shows the dependencies).
 */
export function waitReasonInfo(
  task: Pick<Task, "id" | "status" | "active_run_id" | "updated_at">,
  reasons: Record<string, WaitReason> | undefined,
  providers?: Record<string, { display_name?: string }>
): WaitReasonInfo | null {
  if (task.active_run_id || !QUEUED_STATUSES.includes(task.status)) return null;
  const w = reasons?.[task.id];
  if (!w || w.reason === "waiting_for_dependencies") return null;
  // A reason recorded before the task last changed describes an older state.
  if (w.at && task.updated_at && Date.parse(w.at) < Date.parse(task.updated_at)) return null;

  const role = w.role ? roleLabel(w.role) : "bước tiếp theo";
  const time = w.at
    ? new Date(w.at).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" })
    : "";
  const checked = time ? ` (kiểm tra lúc ${time})` : "";
  const count = /\((\d+\/\d+)\)/.exec(w.detail || "")?.[1];

  switch (w.reason) {
    case "global_concurrency_cap":
      return {
        short: count ? `Chờ slot ${count}` : "Chờ slot",
        long: `Đã đủ số agent chạy cùng lúc${count ? ` (${count})` : ""}. Task sẽ tự chạy ${role} khi có agent khác xong${checked}.`,
      };
    case "provider_concurrency_cap": {
      const names = (w.providers || []).map((p) => providerLabel(p, providers)).join(", ");
      return {
        short: names ? `Chờ slot ${names}` : "Chờ slot provider",
        long: `Provider ${names || "được chọn"} đã chạy đủ số agent cho phép. Task sẽ tự chạy ${role} khi provider có slot trống${checked}.`,
      };
    }
    case "project_write_lock":
      return {
        short: count ? `Chờ khóa project ${count}` : "Chờ khóa project",
        long: `Project đã đủ số agent sửa code cùng lúc${count ? ` (${count})` : ""}. Task sẽ tự chạy ${role} khi một agent khác của project này xong. Có thể tăng max_parallel_writers của project${checked}.`,
      };
    case "creating_worktree": {
      const mins = Math.floor((w.elapsed_seconds || 0) / 60);
      return {
        short: "Đang tạo worktree",
        long: `Orca đang checkout worktree riêng cho task này${mins > 0 ? ` (đã ${mins} phút)` : ""}. Repo Unity lớn có thể mất vài phút; xong sẽ tự chạy ${role}${checked}.`,
      };
    }
    case "worktree_error":
      return {
        short: "Lỗi tạo worktree",
        long: `Tạo worktree thất bại, lần kiểm tra sau sẽ thử lại: ${w.detail || "không rõ lỗi"}${checked}.`,
      };
    case "paused":
      return { short: "Đang tạm dừng", long: `Hệ thống đang tạm dừng${checked}.` };
    case "machine_offline":
      return {
        short: "Máy thợ mất kết nối",
        long: `${w.detail || "Máy thợ của task đang mất kết nối."} Task chờ máy có mạng lại; quá lâu sẽ hỏi bạn trong "Cần bạn"${checked}.`,
      };
    case "machine_busy":
      return {
        short: count ? `Chờ máy ${count}` : "Chờ máy",
        long: `Máy đang giữ worktree của task đã chạy đủ số agent (${w.detail || ""}). Task sẽ tự chạy ${role} khi máy có slot trống${checked}.`,
      };
    case "no_machine":
      return {
        short: "Chờ máy trống",
        long: `${w.detail || "Các máy đều đầy slot hoặc đang mất kết nối."} Task sẽ tự chạy ${role} khi có máy trống${checked}.`,
      };
    case "no_agent_on_machine":
      return {
        short: "Máy thiếu agent",
        long: `Máy không có agent phù hợp để chạy ${role}: ${w.detail || ""}. Cài agent đó trên máy hoặc đổi danh sách agents trong config/machines.yaml${checked}.`,
      };
    case "repo_missing_on_machine":
      return {
        short: "Máy chưa có repo",
        long: `${w.detail || "Máy thợ chưa clone dự án này."} Clone dự án trên máy đó qua Orca rồi task sẽ tự chạy${checked}.`,
      };
    case "agent_api_url_missing":
      return {
        short: "Thiếu địa chỉ HQ",
        long: `${w.detail || ""} Máy thợ cần địa chỉ này để tải prompt và gửi kết quả${checked}.`,
      };
    case "prepare_failed":
      return {
        short: "Lỗi chuẩn bị worktree",
        long: `Chưa chuẩn bị được worktree, lần kiểm tra sau sẽ thử lại: ${w.detail || "không rõ lỗi"}${checked}.`,
      };
    default:
      return {
        short: "Đang chờ",
        long: `${w.detail || w.reason}${checked}`,
      };
  }
}

export function progressStepIndex(status: TaskStatus): number {
  if (status === "backlog" || status === "todo") return 0;
  if (status === "planning" || status === "need_input") return 1;
  if (status === "in_progress" || status === "ci_running" || status === "changes_requested") return 2;
  if (status === "ai_cross_review") return 3;
  if (status === "ready_for_human" || isMerged(status)) return 4;
  return 2; // blocked
}

export const PROGRESS_STEPS = ["Kế hoạch", "Viết code", "AI review", "Bạn duyệt"];

export const TIER_LABELS: Record<string, string> = {
  strong: "Mạnh nhất",
  balanced: "Cân bằng",
  fast: "Nhanh",
  long_context: "Ngữ cảnh lớn",
};

export function tierLabel(tier?: string | null): string {
  if (!tier) return "Mặc định";
  return TIER_LABELS[tier] || tier;
}

export const PRIORITY_OPTIONS: Array<{ value: number; label: string; tone: Tone }> = [
  { value: -1, label: "Thấp", tone: "neutral" },
  { value: 0, label: "Bình thường", tone: "neutral" },
  { value: 1, label: "Cao", tone: "amber" },
  { value: 2, label: "Khẩn cấp", tone: "rose" },
];

export function priorityMeta(val: number): { value: number; label: string; tone: Tone } {
  if (val <= -1) return PRIORITY_OPTIONS[0];
  if (val === 0) return PRIORITY_OPTIONS[1];
  if (val === 1) return PRIORITY_OPTIONS[2];
  return PRIORITY_OPTIONS[3];
}

export const EFFORT_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "Mặc định" },
  { value: "low", label: "Thấp" },
  { value: "medium", label: "Vừa" },
  { value: "high", label: "Cao" },
  { value: "xhigh", label: "Rất cao" },
  { value: "max", label: "Tối đa" },
  { value: "ultra", label: "Siêu sâu" },
];

export function effortOptionsForModel(efforts?: string[]): Array<{ value: string; label: string }> {
  const allowed = efforts && efforts.length > 0 ? efforts : ["low", "medium", "high", "xhigh", "max"];
  const byValue = new Map(EFFORT_OPTIONS.map((o) => [o.value, o]));
  const result: Array<{ value: string; label: string }> = [EFFORT_OPTIONS[0]];
  for (const key of allowed) {
    result.push(byValue.get(key) || { value: key, label: key });
  }
  return result;
}

export const AGENT_MODEL_PRESETS: Record<string, AgentModelOption[]> = {
  claude: [
    { value: "claude-opus-5-5", label: "Claude Opus 5.5 (Mạnh nhất)" },
    { value: "claude-fable-5-2", label: "Claude Fable 5.2 (Suy luận sâu)" },
    { value: "claude-sonnet-5-5", label: "Claude Sonnet 5.5 (Cân bằng)" },
    { value: "claude-haiku-5-5", label: "Claude Haiku 5.5 (Nhanh)" },
    { value: "opus", label: "Alias: opus (luôn dùng Opus mới nhất)" },
    { value: "fable", label: "Alias: fable (luôn dùng Fable mới nhất)" },
    { value: "sonnet", label: "Alias: sonnet (luôn dùng Sonnet mới nhất)" },
    { value: "haiku", label: "Alias: haiku (luôn dùng Haiku mới nhất)" },
  ],
  codex: [
    { value: "gpt-6.2-sol", label: "GPT-6.2-Sol" },
    { value: "gpt-6.2-astra", label: "GPT-6.2-Astra" },
    { value: "gpt-6.1-terra", label: "GPT-6.1 Terra" },
    { value: "gpt-6.1-sol", label: "GPT-6.1-Sol" },
    { value: "gpt-6-astra", label: "GPT-6-Astra" },
    { value: "gpt-6-sol", label: "GPT-6-Sol" },
    { value: "gpt-6-luna", label: "GPT-6-Luna" },
  ],
  antigravity: [
    { value: "gemini-4-neon-high", label: "Gemini 4 Neon (High)" },
    { value: "gemini-4-neon-xhigh", label: "Gemini 4 Neon (XHigh)" },
    { value: "gemini-4-carbon-high", label: "Gemini 4 Carbon (High)" },
    { value: "gemini-4-argon-high", label: "Gemini 4 Argon (High)" },
    { value: "gemini-4-hydrogen-high", label: "Gemini 4 Hydrogen (High)" },
    { value: "gemini-3.8-flash-high", label: "Gemini 3.8 Flash (High)" },
  ],
  copilot: [
    { value: "claude-opus-5-5", label: "Claude Opus 5.5" },
    { value: "claude-sonnet-5-5", label: "Claude Sonnet 5.5" },
    { value: "gpt-6.2-sol", label: "GPT-6.2-Sol" },
  ],
  opencode: [
    { value: "opencode/gpt-6-astra", label: "opencode/gpt-6-astra" },
    { value: "opencode/claude-opus-5-5", label: "opencode/claude-opus-5-5" },
    { value: "opencode/claude-sonnet-5-5", label: "opencode/claude-sonnet-5-5" },
    { value: "opencode/gemini-4-neon", label: "opencode/gemini-4-neon" },
  ],
};

export function modelPresetsForProvider(
  providerId: string,
  prov?: { orca_agent?: string }
): AgentModelOption[] {
  const key = (prov?.orca_agent || providerId).toLowerCase();
  return AGENT_MODEL_PRESETS[key] || [];
}

export interface RolePreset {
  id: string;
  title: string;
  permissions: "read_only" | "workspace_write";
  preferred_vendor: "google" | "anthropic" | "openai";
  tier: string;
  purpose: string;
}

export const ROLE_PRESETS: RolePreset[] = [
  {
    id: "qa_agent",
    title: "Kiểm thử QA",
    permissions: "read_only",
    preferred_vendor: "google",
    tier: "balanced",
    purpose: "Kiểm tra kịch bản edge-case và tài liệu nghiệm thu.",
  },
  {
    id: "perf_profiler",
    title: "Tối ưu hiệu năng",
    permissions: "read_only",
    preferred_vendor: "anthropic",
    tier: "strong",
    purpose: "Phân tích GC Alloc, draw calls và bottleneck trong Unity.",
  },
  {
    id: "security_auditor",
    title: "Kiểm tra bảo mật",
    permissions: "read_only",
    preferred_vendor: "anthropic",
    tier: "strong",
    purpose: "Rà soát keystore, API key, quyền Android/iOS và lỗ hổng.",
  },
  {
    id: "ui_polish",
    title: "Tinh chỉnh UI/UX",
    permissions: "workspace_write",
    preferred_vendor: "openai",
    tier: "balanced",
    purpose: "Hoàn thiện giao diện, bố cục và phản hồi người dùng.",
  },
];
