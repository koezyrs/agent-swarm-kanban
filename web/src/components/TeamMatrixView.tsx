import React, { useEffect, useMemo, useState } from "react";
import { Download, Edit3, FileText, Plus, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { api } from "../api";
import { useDirtySnapshot } from "../hooks";
import {
  ROLE_PRESETS,
  T,
  effortOptionsForModel,
  modelPresetsForProvider,
  providerLabel,
  roleLabel,
  tierLabel,
} from "../i18n";
import type {
  AgentModelOption,
  BoardPayload,
  ProviderConfig,
  ResolvedRole,
  RoleConfig,
  RoleRef,
} from "../types";
import { RoleOverrideSelect, SegmentedPills } from "./Selectors";
import { Sheet, SheetCloseButton } from "./Sheet";

interface TeamMatrixViewProps {
  board: BoardPayload;
  onRefresh: () => Promise<void>;
  notify: (msg: string) => void;
}

const CORE_ROLES = new Set(["planner", "implementer", "ci_fixer", "reviewer"]);
const STANDARD_VENDORS = ["anthropic", "openai", "google", "github"];

export const TeamMatrixView: React.FC<TeamMatrixViewProps> = ({
  board,
  onRefresh,
  notify,
}) => {
  const providerIds = Object.keys(board.providers);
  const [editingRole, setEditingRole] = useState<{
    id: string;
    data: RoleConfig;
    isNew: boolean;
  } | null>(null);
  const [promptEditor, setPromptEditor] = useState<{
    roleId: string;
    content: string;
  } | null>(null);
  const [editingProvider, setEditingProvider] = useState<{
    id: string;
    data: ProviderConfig;
  } | null>(null);
  const [orcaAgents, setOrcaAgents] = useState<Array<{
    id: string;
    name: string;
    default?: boolean;
  }> | null>(null);
  const [providerModels, setProviderModels] = useState<
    Record<string, { source: string; models: AgentModelOption[] }>
  >({});
  const [modelsLoading, setModelsLoading] = useState(false);
  const [customModelTiers, setCustomModelTiers] = useState<Record<string, boolean>>({});
  const [customVendorMode, setCustomVendorMode] = useState(false);

  const [simImpl, setSimImpl] = useState(
    () => board.roles.implementer?.primary?.provider || providerIds[0] || ""
  );
  const [simResult, setSimResult] = useState<ResolvedRole | null>(null);
  const [simErr, setSimErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const providerKey = providerIds.join(",");
  useEffect(() => {
    if (providerIds.length > 0 && !board.providers[simImpl]) {
      setSimImpl(board.roles.implementer?.primary?.provider || providerIds[0]);
    }
  }, [providerKey, simImpl]);

  // Resolve the reviewer only when the role/provider config really changes,
  // not on every board poll (the board object is new each time).
  const resolveKey = useMemo(
    () => JSON.stringify([board.roles, board.providers]),
    [board.roles, board.providers]
  );

  const roleDirty = useDirtySnapshot(editingRole);
  const promptDirty = useDirtySnapshot(promptEditor);
  const providerDirty = useDirtySnapshot(editingProvider);

  const roleRefToKey = (ref?: RoleRef) => {
    if (!ref?.provider) return "";
    const tiers = Object.keys(board.providers[ref.provider]?.tiers || {});
    const t = ref.tier || tiers[0] || "balanced";
    return `${ref.provider}:${t}`;
  };

  const keyToRoleRef = (val: string): RoleRef | null => {
    if (!val) return null;
    const [provider, tier] = val.split(":");
    const tiers = Object.keys(board.providers[provider]?.tiers || {});
    return { provider, tier: tier || tiers[0] || "balanced" };
  };

  const resolvePresetProvider = (preferredVendor: string): string => {
    const match = Object.entries(board.providers).find(([, p]) => p.vendor === preferredVendor);
    return match?.[0] || providerIds[0] || "";
  };

  // Auto-resolve cross-vendor reviewer whenever implementer selection changes
  useEffect(() => {
    if (!simImpl) return;
    let cancelled = false;
    api
      .resolveRole({
        role_id: "reviewer",
        workflow_id: "feature-mechanic",
        implementer_provider: simImpl,
      })
      .then((res) => {
        if (!cancelled) {
          setSimResult(res.resolved);
          setSimErr(null);
        }
      })
      .catch((ex) => {
        if (!cancelled) {
          setSimResult(null);
          setSimErr((ex as Error).message);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [simImpl, resolveKey]);

  const openPrompt = async (roleId: string) => {
    try {
      const res = await api.getRolePrompt(roleId);
      setPromptEditor({ roleId, content: res.content });
    } catch (ex) {
      notify(`Lỗi đọc prompt: ${(ex as Error).message}`);
    }
  };

  const openNewRole = () => {
    const p0 = ROLE_PRESETS[0];
    const provId = resolvePresetProvider(p0.preferred_vendor);
    const provTiers = Object.keys(board.providers[provId]?.tiers || {});
    const tier = provTiers.includes(p0.tier) ? p0.tier : provTiers[0] || "balanced";
    setEditingRole({
      id: p0.id,
      isNew: true,
      data: {
        title: p0.title,
        permissions: p0.permissions,
        prompt: `prompts/${p0.id}.md`,
        purpose: p0.purpose,
        primary: { provider: provId, tier },
        fallback: [],
      },
    });
  };

  const openOrcaAgentsModal = async () => {
    setBusy(true);
    try {
      const res = await api.getOrcaAgents();
      setOrcaAgents(res.agents);
    } catch (ex) {
      notify(`Không đọc được danh sách Agent từ Orca: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const loadProviderModels = async (pid: string, refresh = false) => {
    if (!refresh && providerModels[pid]) return;
    setModelsLoading(true);
    try {
      const res = await api.getProviderModels(pid, refresh);
      setProviderModels((prev) => ({
        ...prev,
        [pid]: { source: res.source, models: res.models },
      }));
    } catch (ex) {
      // Built-in presets still work; only an explicit refresh reports the failure.
      if (refresh) notify(T.error((ex as Error).message));
    } finally {
      setModelsLoading(false);
    }
  };

  const handleAddOrcaAgent = async (agent: { id: string; name: string }) => {
    setBusy(true);
    try {
      await api.addProvider({
        provider_id: agent.id,
        display_name: agent.name || agent.id,
        orca_agent: agent.id,
        max_concurrent: 2,
      });
      notify(`Đã thêm ${agent.name || agent.id} từ Orca`);
      await onRefresh();
    } catch (ex) {
      notify(`Lỗi thêm Agent: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteProvider = async (pid: string) => {
    if (!window.confirm(T.confirmDeleteProvider(providerLabel(pid, board.providers)))) return;
    setBusy(true);
    try {
      await api.deleteProvider(pid);
      notify(`Đã gỡ ${providerLabel(pid, board.providers)}`);
      await onRefresh();
    } catch (ex) {
      notify(`Không thể gỡ: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const saveRole = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingRole) return;
    setBusy(true);
    try {
      if (editingRole.isNew) {
        await api.createRole({ role_id: editingRole.id, ...editingRole.data });
      } else {
        await api.upsertRole(editingRole.id, editingRole.data);
      }
      notify(`Đã lưu vai trò ${editingRole.id}`);
      setEditingRole(null);
      await onRefresh();
    } catch (ex) {
      notify(`Lỗi: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const savePrompt = async () => {
    if (!promptEditor) return;
    setBusy(true);
    try {
      await api.saveRolePrompt(promptEditor.roleId, promptEditor.content);
      notify(`Đã lưu prompt cho ${promptEditor.roleId}`);
      setPromptEditor(null);
    } catch (ex) {
      notify(`Lỗi: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const saveProvider = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingProvider) return;
    setBusy(true);
    try {
      await api.updateProvider(editingProvider.id, editingProvider.data);
      notify(`Đã cập nhật ${providerLabel(editingProvider.id, board.providers)}`);
      setEditingProvider(null);
      await onRefresh();
    } catch (ex) {
      notify(`Lỗi: ${(ex as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const toggleCrossVendorCandidate = (pid: string) => {
    if (!editingRole) return;
    const current = editingRole.data.candidates || [];
    const exists = current.some((c) => c.provider === pid);
    if (exists) {
      const next = current.filter((c) => c.provider !== pid);
      const distinctVendors = new Set(
        next.map((c) => board.providers[c.provider]?.vendor || c.provider)
      );
      if (distinctVendors.size < 2) {
        notify("Cần ít nhất 2 nhà cung cấp khác hãng cho kiểm định chéo.");
        return;
      }
      setEditingRole({
        ...editingRole,
        data: { ...editingRole.data, candidates: next },
      });
    } else {
      const provTiers = Object.keys(board.providers[pid]?.tiers || {});
      const tier = provTiers.includes("strong") ? "strong" : provTiers[0] || "balanced";
      setEditingRole({
        ...editingRole,
        data: { ...editingRole.data, candidates: [...current, { provider: pid, tier }] },
      });
    }
  };

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div className="page-header" style={{ marginBottom: 2 }}>
        <div className="page-title-block">
          <h1>Đội ngũ & Agent từ Orca</h1>
        </div>
        <button className="btn btn-primary btn-sm" onClick={openNewRole}>
          <Plus size={14} /> Thêm vai trò
        </button>
      </div>

      {/* Compact 1-Line Cross-Vendor Bar */}
      <div
        className="surface"
        style={{
          padding: "10px 14px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <ShieldCheck size={16} style={{ color: "var(--emerald-fg)" }} />
          <span style={{ fontSize: 13, fontWeight: 500 }}>Kiểm định chéo tự động:</span>
          <span style={{ fontSize: 13, color: "var(--text-secondary)" }}>Nếu lập trình là</span>
          <select
            className="select"
            style={{ padding: "4px 8px" }}
            value={simImpl}
            onChange={(e) => setSimImpl(e.target.value)}
          >
            {providerIds.map((pid) => (
              <option key={pid} value={pid}>
                {providerLabel(pid, board.providers)}
              </option>
            ))}
          </select>
          <span style={{ fontSize: 13, color: "var(--text-secondary)" }}>→ Reviewer sẽ là</span>
          {simErr ? (
            <span className="badge tone-rose">{simErr}</span>
          ) : simResult ? (
            <span className="badge tone-emerald">
              {providerLabel(simResult.provider_id, board.providers)} ({simResult.vendor})
            </span>
          ) : null}
        </div>
      </div>

      {/* Role List */}
      <div className="surface">
        <div className="surface-head">
          <h3 className="surface-title">Vai trò trong đội ngũ ({Object.keys(board.roles).length})</h3>
        </div>
        <div style={{ display: "grid", gap: 8 }}>
          {Object.entries(board.roles).map(([id, role]) => (
            <div key={id} className="role-row">
              <div style={{ display: "grid", gap: 3 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 13.5 }}>{roleLabel(id, role.title)}</strong>
                  <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                    {id}
                  </span>
                  <span className={`badge ${role.permissions === "read_only" ? "tone-emerald" : "tone-amber"}`}>
                    {role.permissions === "read_only" ? "Chỉ đọc" : "Ghi mã"}
                  </span>
                </div>
                <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                  {role.cross_vendor_with
                    ? `Tự động chọn khác hãng với ${roleLabel(role.cross_vendor_with)} (${(
                        role.candidates || []
                      )
                        .map((c) => providerLabel(c.provider, board.providers))
                        .join(" / ")})`
                    : `Chính: ${providerLabel(role.primary?.provider, board.providers)}${
                        role.primary?.tier ? ` (${tierLabel(role.primary.tier)})` : ""
                      }${
                        role.fallback?.length
                          ? ` · Dự phòng: ${role.fallback
                              .map((f) => providerLabel(f.provider, board.providers))
                              .join(", ")}`
                          : ""
                      }`}
                </div>
              </div>

              <div style={{ display: "flex", gap: 6 }}>
                <button
                  className="btn btn-sm"
                  onClick={() =>
                    setEditingRole({
                      id,
                      isNew: false,
                      data: JSON.parse(JSON.stringify(role)),
                    })
                  }
                >
                  <Edit3 size={12} /> Sửa
                </button>
                <button className="btn btn-sm" onClick={() => openPrompt(id)}>
                  <FileText size={12} /> Prompt
                </button>
                {!CORE_ROLES.has(id) && (
                  <button
                    className="btn btn-rose btn-sm"
                    disabled={busy}
                    onClick={async () => {
                      if (!window.confirm(T.confirmDeleteRole(roleLabel(id, role.title)))) return;
                      setBusy(true);
                      try {
                        await api.deleteRole(id);
                        notify(`Đã xóa vai trò ${id}`);
                        await onRefresh();
                      } catch (ex) {
                        notify(T.error((ex as Error).message));
                      } finally {
                        setBusy(false);
                      }
                    }}
                    aria-label={`Xóa ${id}`}
                  >
                    <Trash2 size={12} />
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Orca-Backed Agent Pool */}
      <div className="surface">
        <div className="surface-head">
          <h3 className="surface-title">Agent từ Orca ({providerIds.length})</h3>
          <button className="btn btn-sm" onClick={openOrcaAgentsModal} disabled={busy}>
            <Download size={13} /> Thêm từ Orca
          </button>
        </div>
        <div className="grid-cards">
          {Object.entries(board.providers).map(([pid, prov]) => (
            <div key={pid} className="stat-tile" style={{ display: "grid", gap: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div>
                  <strong style={{ fontSize: 14 }}>{providerLabel(pid, board.providers)}</strong>
                  <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    orca: {prov.orca_agent || prov.cli_binary} · {prov.vendor}
                  </div>
                </div>
                <span className="badge tone-indigo">Tối đa {prov.max_concurrent} luồng</span>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                {Object.entries(prov.tiers).map(([tierName, t]) => (
                  <span key={tierName} className="badge tone-neutral">
                    {tierLabel(tierName)}:{" "}
                    <span className="mono">{t.model || "mặc định"}</span>
                  </span>
                ))}
              </div>

              <div style={{ display: "flex", gap: 6 }}>
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    setCustomModelTiers({});
                    setCustomVendorMode(!STANDARD_VENDORS.includes(prov.vendor));
                    setEditingProvider({ id: pid, data: JSON.parse(JSON.stringify(prov)) });
                    loadProviderModels(pid, false);
                  }}
                >
                  <Edit3 size={12} /> Cấu hình
                </button>
                <button
                  className="btn btn-rose btn-sm"
                  disabled={busy || providerIds.length <= 1}
                  onClick={() => handleDeleteProvider(pid)}
                  aria-label={`Gỡ ${pid}`}
                >
                  <Trash2 size={12} />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Add Agent from Orca Modal */}
      {orcaAgents && (
        <Sheet onClose={() => setOrcaAgents(null)} label="Thêm Agent từ Orca">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>Thêm Agent từ Orca ({orcaAgents.length})</h3>
              <SheetCloseButton />
            </div>
            <div style={{ display: "grid", gap: 8, maxHeight: "60dvh", overflowY: "auto" }}>
              {orcaAgents.map((agent) => {
                const added = Object.entries(board.providers).some(
                  ([pid, p]) => pid === agent.id || p.orca_agent === agent.id
                );
                return (
                  <div key={agent.id} className="role-row">
                    <div>
                      <strong style={{ fontSize: 13.5 }}>{agent.name}</strong>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                        id: {agent.id}
                      </div>
                    </div>
                    {added ? (
                      <span className="badge tone-emerald">Đã thêm</span>
                    ) : (
                      <button
                        className="btn btn-primary btn-sm"
                        disabled={busy}
                        onClick={() => handleAddOrcaAgent(agent)}
                      >
                        Thêm
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
        </Sheet>
      )}

      {/* Edit Role Modal */}
      {editingRole && (
        <Sheet onClose={() => setEditingRole(null)} dirty={roleDirty} label="Vai trò">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>
                {editingRole.isNew
                  ? "Thêm vai trò mới"
                  : `Sửa vai trò: ${roleLabel(editingRole.id, editingRole.data.title)}`}
              </h3>
              <SheetCloseButton />
            </div>
            <form onSubmit={saveRole} className="form-grid">
              {editingRole.isNew && (
                <>
                  <div className="field">
                    <span>Chọn nhanh mẫu vai trò</span>
                    <div className="pill-group">
                      {ROLE_PRESETS.map((preset) => (
                        <button
                          key={preset.id}
                          type="button"
                          className={`pill-opt ${editingRole.id === preset.id ? "active" : ""}`}
                          onClick={() => {
                            const provId = resolvePresetProvider(preset.preferred_vendor);
                            const provTiers = Object.keys(board.providers[provId]?.tiers || {});
                            const tier = provTiers.includes(preset.tier)
                              ? preset.tier
                              : provTiers[0] || "balanced";
                            setEditingRole({
                              id: preset.id,
                              isNew: true,
                              data: {
                                title: preset.title,
                                permissions: preset.permissions,
                                prompt: `prompts/${preset.id}.md`,
                                purpose: preset.purpose,
                                primary: { provider: provId, tier },
                                fallback: [],
                              },
                            });
                          }}
                        >
                          {preset.title}
                        </button>
                      ))}
                      <button
                        type="button"
                        className={`pill-opt ${
                          !ROLE_PRESETS.some((p) => p.id === editingRole.id) ? "active" : ""
                        }`}
                        onClick={() =>
                          setEditingRole({
                            id: "",
                            isNew: true,
                            data: {
                              title: "",
                              permissions: "read_only",
                              prompt: "",
                              purpose: "",
                              primary: { provider: providerIds[0] || "", tier: "balanced" },
                              fallback: [],
                            },
                          })
                        }
                      >
                        Tùy chỉnh
                      </button>
                    </div>
                  </div>

                  <label className="field">
                    <span>Mã vai trò (chữ thường, gạch dưới)</span>
                    <input
                      className="input mono"
                      placeholder="vd: audio_qa"
                      value={editingRole.id}
                      onChange={(e) => setEditingRole({ ...editingRole, id: e.target.value })}
                    />
                  </label>
                </>
              )}

              <label className="field">
                <span>Tên hiển thị</span>
                <input
                  className="input"
                  value={editingRole.data.title}
                  onChange={(e) =>
                    setEditingRole({
                      ...editingRole,
                      data: { ...editingRole.data, title: e.target.value },
                    })
                  }
                />
              </label>

              <div className="field">
                <span>Quyền hạn</span>
                <SegmentedPills<"read_only" | "workspace_write">
                  options={[
                    { value: "read_only", label: "Chỉ đọc (không sửa code)" },
                    { value: "workspace_write", label: "Được ghi mã nguồn" },
                  ]}
                  value={editingRole.data.permissions}
                  onChange={(val) =>
                    setEditingRole({
                      ...editingRole,
                      data: { ...editingRole.data, permissions: val },
                    })
                  }
                />
              </div>

              {!editingRole.data.cross_vendor_with ? (
                <>
                  <div className="form-grid form-grid-2">
                    <label className="field">
                      <span>Agent chính</span>
                      <select
                        className="select"
                        value={editingRole.data.primary?.provider || providerIds[0]}
                        onChange={(e) => {
                          const prov = e.target.value;
                          const firstTier =
                            Object.keys(board.providers[prov]?.tiers || {})[0] || "balanced";
                          setEditingRole({
                            ...editingRole,
                            data: {
                              ...editingRole.data,
                              primary: { provider: prov, tier: firstTier },
                            },
                          });
                        }}
                      >
                        {providerIds.map((pid) => (
                          <option key={pid} value={pid}>
                            {providerLabel(pid, board.providers)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="field">
                      <span>Mức hiệu năng</span>
                      <select
                        className="select"
                        value={editingRole.data.primary?.tier || ""}
                        onChange={(e) =>
                          setEditingRole({
                            ...editingRole,
                            data: {
                              ...editingRole.data,
                              primary: {
                                provider: editingRole.data.primary?.provider || providerIds[0],
                                tier: e.target.value,
                              },
                            },
                          })
                        }
                      >
                        {Object.keys(
                          board.providers[editingRole.data.primary?.provider || providerIds[0]]
                            ?.tiers || {}
                        ).map((t) => (
                          <option key={t} value={t}>
                            {tierLabel(t)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>

                  <label className="field">
                    <span>Agent dự phòng</span>
                    <RoleOverrideSelect
                      providers={board.providers}
                      value={roleRefToKey(editingRole.data.fallback?.[0])}
                      defaultLabel="Không dùng dự phòng"
                      onChange={(val) => {
                        const ref = keyToRoleRef(val);
                        setEditingRole({
                          ...editingRole,
                          data: {
                            ...editingRole.data,
                            fallback: ref ? [ref] : [],
                          },
                        });
                      }}
                    />
                  </label>
                </>
              ) : (
                <div className="surface" style={{ padding: 12, display: "grid", gap: 10, background: "var(--bg-lane)" }}>
                  <div className="field">
                    <span>Ứng viên kiểm định chéo (luôn chọn khác hãng Lập trình viên)</span>
                    <div className="pill-group">
                      {providerIds.map((pid) => {
                        const selected = (editingRole.data.candidates || []).some(
                          (c) => c.provider === pid
                        );
                        return (
                          <button
                            key={pid}
                            type="button"
                            className={`pill-opt ${selected ? "active" : ""}`}
                            onClick={() => toggleCrossVendorCandidate(pid)}
                          >
                            {providerLabel(pid, board.providers)}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  {(editingRole.data.candidates || []).map((cand) => (
                    <div
                      key={cand.provider}
                      style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}
                    >
                      <span style={{ fontSize: 12.5, fontWeight: 500 }}>
                        {providerLabel(cand.provider, board.providers)}
                      </span>
                      <select
                        className="select"
                        style={{ minWidth: 150 }}
                        value={cand.tier || ""}
                        onChange={(e) =>
                          setEditingRole({
                            ...editingRole,
                            data: {
                              ...editingRole.data,
                              candidates: (editingRole.data.candidates || []).map((c) =>
                                c.provider === cand.provider ? { ...c, tier: e.target.value } : c
                              ),
                            },
                          })
                        }
                      >
                        {Object.keys(board.providers[cand.provider]?.tiers || {}).map((t) => (
                          <option key={t} value={t}>
                            {tierLabel(t)}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              )}

              <label className="field">
                <span>Mô tả nhiệm vụ</span>
                <textarea
                  className="textarea"
                  value={editingRole.data.purpose || ""}
                  onChange={(e) =>
                    setEditingRole({
                      ...editingRole,
                      data: { ...editingRole.data, purpose: e.target.value },
                    })
                  }
                />
              </label>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="button" className="btn" onClick={() => setEditingRole(null)}>
                  Hủy
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  Lưu vai trò
                </button>
              </div>
            </form>
        </Sheet>
      )}

      {/* Prompt Editor Modal */}
      {promptEditor && (
        <Sheet
          onClose={() => setPromptEditor(null)}
          dirty={promptDirty}
          label="Prompt"
          panelStyle={{ maxWidth: 740 }}
        >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>Sửa Prompt: {roleLabel(promptEditor.roleId)}</h3>
              <SheetCloseButton />
            </div>
            <textarea
              className="textarea mono"
              style={{ minHeight: 360 }}
              value={promptEditor.content}
              onChange={(e) => setPromptEditor({ ...promptEditor, content: e.target.value })}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button className="btn" onClick={() => setPromptEditor(null)}>
                Hủy
              </button>
              <button className="btn btn-primary" disabled={busy} onClick={savePrompt}>
                Lưu Prompt
              </button>
            </div>
        </Sheet>
      )}

      {/* Edit Provider Modal */}
      {editingProvider && (
        <Sheet onClose={() => setEditingProvider(null)} dirty={providerDirty} label="Cấu hình agent">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>
                Cấu hình: {providerLabel(editingProvider.id, board.providers)}
              </h3>
              <SheetCloseButton />
            </div>
            <form onSubmit={saveProvider} className="form-grid">
              <div className="form-grid form-grid-2">
                <label className="field">
                  <span>Tên hiển thị</span>
                  <input
                    className="input"
                    value={editingProvider.data.display_name}
                    onChange={(e) =>
                      setEditingProvider({
                        ...editingProvider,
                        data: { ...editingProvider.data, display_name: e.target.value },
                      })
                    }
                  />
                </label>

                <div className="field">
                  <span>Hãng (để phân tách kiểm định chéo)</span>
                  {customVendorMode ? (
                    <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      <input
                        className="input mono"
                        style={{ flex: 1, minWidth: 0 }}
                        value={editingProvider.data.vendor}
                        onChange={(e) =>
                          setEditingProvider({
                            ...editingProvider,
                            data: { ...editingProvider.data, vendor: e.target.value },
                          })
                        }
                      />
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setCustomVendorMode(false)}
                      >
                        Chọn nhanh
                      </button>
                    </div>
                  ) : (
                    <SegmentedPills<string>
                      options={[
                        ...STANDARD_VENDORS.map((v) => ({ value: v, label: v })),
                        { value: "__custom__", label: "Khác..." },
                      ]}
                      value={editingProvider.data.vendor}
                      onChange={(val) => {
                        if (val === "__custom__") {
                          setCustomVendorMode(true);
                          return;
                        }
                        setEditingProvider({
                          ...editingProvider,
                          data: { ...editingProvider.data, vendor: val },
                        });
                      }}
                    />
                  )}
                </div>
              </div>

              <div className="field">
                <span>Số luồng chạy song song tối đa</span>
                <SegmentedPills<number>
                  options={(() => {
                    const nums = [1, 2, 3, 4, 5, 6];
                    if (!nums.includes(editingProvider.data.max_concurrent)) {
                      nums.push(editingProvider.data.max_concurrent);
                      nums.sort((a, b) => a - b);
                    }
                    return nums.map((n) => ({ value: n, label: `${n} luồng` }));
                  })()}
                  value={editingProvider.data.max_concurrent}
                  onChange={(val) =>
                    setEditingProvider({
                      ...editingProvider,
                      data: { ...editingProvider.data, max_concurrent: val },
                    })
                  }
                />
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  paddingTop: 2,
                }}
              >
                <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                  Danh sách model:{" "}
                  <strong style={{ color: "var(--text-primary)" }}>
                    {modelsLoading
                      ? "Đang tải từ CLI..."
                      : providerModels[editingProvider.id]?.source || "Mặc định"}
                  </strong>
                </span>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  disabled={modelsLoading}
                  onClick={() => loadProviderModels(editingProvider.id, true)}
                >
                  <RefreshCw size={12} /> Làm mới model
                </button>
              </div>

              {Object.entries(editingProvider.data.tiers).map(([tierName, tier]) => {
                const liveInfo = providerModels[editingProvider.id];
                const presets =
                  liveInfo && liveInfo.models.length > 0
                    ? liveInfo.models
                    : modelPresetsForProvider(editingProvider.id, editingProvider.data);
                const selectedOption = presets.find((p) => p.value === tier.model);
                const effortOpts = effortOptionsForModel(selectedOption?.efforts);
                const presetMatch = Boolean(selectedOption);
                const isCustomInput = Boolean(customModelTiers[tierName]);

                return (
                  <div key={tierName} className="stat-tile" style={{ display: "grid", gap: 10 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <strong>{tierLabel(tierName)}</strong>
                      <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                        {tierName}
                      </span>
                    </div>

                    <label className="field">
                      <span>Model</span>
                      {isCustomInput ? (
                        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                          <input
                            className="input mono"
                            style={{ flex: 1, minWidth: 0 }}
                            placeholder="Nhập model ID (hoặc để trống)..."
                            value={tier.model || ""}
                            onChange={(e) => {
                              const nextModel = e.target.value || null;
                              setEditingProvider({
                                ...editingProvider,
                                data: {
                                  ...editingProvider.data,
                                  tiers: {
                                    ...editingProvider.data.tiers,
                                    [tierName]: {
                                      model: nextModel,
                                      effort: nextModel ? tier.effort : null,
                                    },
                                  },
                                },
                              });
                            }}
                            autoFocus
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              setCustomModelTiers((prev) => ({ ...prev, [tierName]: false }))
                            }
                          >
                            Danh sách
                          </button>
                        </div>
                      ) : (
                        <select
                          className="select"
                          value={tier.model || ""}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (val === "__custom__") {
                              setCustomModelTiers((prev) => ({ ...prev, [tierName]: true }));
                              return;
                            }
                            const nextModel = val || null;
                            const nextOpt = presets.find((p) => p.value === val);
                            const allowedEffs = effortOptionsForModel(nextOpt?.efforts).map(
                              (o) => o.value
                            );
                            const keepEffort =
                              nextModel && tier.effort && allowedEffs.includes(tier.effort)
                                ? tier.effort
                                : null;
                            setEditingProvider({
                              ...editingProvider,
                              data: {
                                ...editingProvider.data,
                                tiers: {
                                  ...editingProvider.data.tiers,
                                  [tierName]: {
                                    model: nextModel,
                                    effort: keepEffort,
                                  },
                                },
                              },
                            });
                          }}
                        >
                          <option value="">Mặc định của CLI</option>
                          {tier.model && !presetMatch && (
                            <option value={tier.model}>{tier.model} (tùy chỉnh)</option>
                          )}
                          {presets.map((p) => (
                            <option key={p.value} value={p.value}>
                              {p.label}
                            </option>
                          ))}
                          <option value="__custom__">✎ Nhập Model khác...</option>
                        </select>
                      )}
                    </label>

                    <div className="field">
                      <span>
                        Mức suy luận (Effort){" "}
                        {!tier.model && (
                          <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>
                            (chọn Model trước)
                          </span>
                        )}
                      </span>
                      <SegmentedPills<string>
                        options={effortOpts}
                        value={tier.effort || ""}
                        disabled={!tier.model}
                        onChange={(val) =>
                          setEditingProvider({
                            ...editingProvider,
                            data: {
                              ...editingProvider.data,
                              tiers: {
                                ...editingProvider.data.tiers,
                                [tierName]: { ...tier, effort: val || null },
                              },
                            },
                          })
                        }
                      />
                    </div>
                  </div>
                );
              })}

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="button" className="btn" onClick={() => setEditingProvider(null)}>
                  Hủy
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  Lưu cấu hình
                </button>
              </div>
            </form>
        </Sheet>
      )}
    </div>
  );
};
