import { useCallback, useEffect, useState } from 'react'
import { Check, ChevronDown, ChevronRight, Cpu, Loader2, Pencil, Plus, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { modelConfigApi, type ModelConfigItem, type ModelConfigDraft } from '../../api/modelConfig'

const HEALTH_LABEL: Record<string, string> = {
  ok: '可用',
  no_tool_call: '不支持工具调用',
  auth_failed: '密钥无效',
  bad_request: '参数被拒',
  unreachable: '连不上',
  error: '出错',
}

/** 只显示主机名：一长串 URL 在列表里没有信息量 */
function hostOf(raw: string): string {
  try {
    return new URL(raw).host
  } catch {
    return raw
  }
}

interface FormState {
  name: string
  base_url: string
  api_key: string
  model: string
  send_thinking: boolean
  thinking: boolean
  send_sampling: boolean
}

const EMPTY_FORM: FormState = {
  name: '',
  base_url: '',
  api_key: '',
  model: '',
  send_thinking: false,
  thinking: true,
  send_sampling: true,
}

function HealthBadge({ item }: { item: ModelConfigItem }) {
  if (item.health === 'unknown') return null
  const ok = item.health === 'ok'
  return (
    <span
      className={`text-[10px] px-1.5 py-0.5 rounded ${
        ok
          ? 'bg-[var(--color-success-bg)] text-[var(--color-success)]'
          : 'bg-[var(--color-danger-bg)] text-[var(--color-danger)]'
      }`}
      title={item.health_detail || ''}
    >
      {HEALTH_LABEL[item.health] || item.health}
    </span>
  )
}

export default function ModelPanel() {
  const [items, setItems] = useState<ModelConfigItem[]>([])
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState<number | 'new' | null>(null)
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [advanced, setAdvanced] = useState(false)
  const [saving, setSaving] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [testResult, setTestResult] = useState<{ health: string; detail: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const data = await modelConfigApi.list()
      setItems(data.items)
    } catch {
      toast.error('加载模型配置失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // 微任务里执行：load 一进来就会 setState，同步调用会触发级联渲染
    // （react-hooks/set-state-in-effect），与 MemoryPanel / NoteTrash 保持一致
    void Promise.resolve().then(() => load())
  }, [load])

  const openNew = () => {
    setForm(EMPTY_FORM)
    setAdvanced(false)
    setTestResult(null)
    setEditing('new')
  }

  const openEdit = (item: ModelConfigItem) => {
    setForm({
      name: item.name,
      base_url: item.base_url,
      // 密钥永远不回显；留空表示不改
      api_key: '',
      model: item.model,
      send_thinking: item.send_thinking,
      thinking: item.thinking,
      send_sampling: item.send_sampling,
    })
    setAdvanced(item.send_thinking || !item.send_sampling)
    setTestResult(null)
    setEditing(item.id)
  }

  const handleSave = async () => {
    if (!form.base_url.trim() || !form.model.trim()) {
      toast.error('Base URL 和模型名要填')
      return
    }
    if (editing === 'new' && !form.api_key.trim()) {
      toast.error('还没填密钥')
      return
    }

    setSaving(true)
    try {
      if (editing === 'new') {
        const res = await modelConfigApi.create({
          name: form.name.trim() || undefined,
          base_url: form.base_url.trim(),
          api_key: form.api_key.trim(),
          model: form.model.trim(),
          send_thinking: form.send_thinking,
          thinking: form.thinking,
          send_sampling: form.send_sampling,
        })
        toast.success(res.message || '已添加')
      } else if (editing) {
        const draft: Partial<ModelConfigDraft> = {
          name: form.name.trim(),
          base_url: form.base_url.trim(),
          model: form.model.trim(),
          send_thinking: form.send_thinking,
          thinking: form.thinking,
          send_sampling: form.send_sampling,
        }
        // 空密钥 = 不改：表单里从不回显明文，留空是常态
        if (form.api_key.trim()) draft.api_key = form.api_key.trim()
        const res = await modelConfigApi.update(editing, draft)
        toast.success(res.message || '已保存')
      }
      setEditing(null)
      await load()
    } catch {
      toast.error('保存失败')
    } finally {
      setSaving(false)
    }
  }

  const handleTestDraft = async () => {
    if (!form.base_url.trim() || !form.model.trim() || !form.api_key.trim()) {
      toast.error('测试需要地址、密钥、模型名')
      return
    }
    setBusyId(-1)
    setTestResult(null)
    try {
      const res = await modelConfigApi.testDraft({
        base_url: form.base_url.trim(),
        api_key: form.api_key.trim(),
        model: form.model.trim(),
        send_thinking: form.send_thinking,
        thinking: form.thinking,
        send_sampling: form.send_sampling,
      })
      setTestResult(res.data)
    } catch {
      setTestResult({ health: 'error', detail: '测试请求失败' })
    } finally {
      setBusyId(null)
    }
  }

  const handleTestSaved = async (item: ModelConfigItem) => {
    setBusyId(item.id)
    try {
      const res = await modelConfigApi.testSaved(item.id)
      toast[res.data.health === 'ok' ? 'success' : 'error'](res.data.detail)
      await load()
    } catch {
      toast.error('测试失败')
    } finally {
      setBusyId(null)
    }
  }

  const handleActivate = async (item: ModelConfigItem) => {
    setBusyId(item.id)
    try {
      const res = await modelConfigApi.activate(item.id)
      toast.success(res.message || '已切换')
      await load()
    } catch {
      toast.error('切换失败')
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (item: ModelConfigItem) => {
    if (!window.confirm(`删除「${item.name}」？这个配置里的密钥也会一起删掉。`)) return
    setBusyId(item.id)
    try {
      await modelConfigApi.remove(item.id)
      toast.success('已删除')
      await load()
    } catch {
      toast.error('删除失败')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="bg-[var(--color-card)] rounded-lg border border-[var(--color-border)] p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Cpu size={18} className="text-[var(--color-text-secondary)]" />
          <p className="text-sm font-medium text-[var(--color-text)]">对话模型</p>
        </div>
        <button
          onClick={openNew}
          className="flex items-center gap-1 px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
        >
          <Plus size={13} /> 添加
        </button>
      </div>

      {loading ? (
        <p className="text-xs text-[var(--color-text-tertiary)]">加载中…</p>
      ) : items.length === 0 ? (
        <p className="text-xs text-[var(--color-text-tertiary)]">还没有配置，用的是服务器自带的模型。</p>
      ) : (
        <div className="space-y-1.5">
          {items.map((item) => (
            <div
              key={item.id}
              className="flex items-center gap-2 px-3 py-2 rounded-md bg-[var(--color-bg-secondary)]"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs font-medium text-[var(--color-text)] truncate">{item.name}</span>
                  {item.is_active && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-accent-bg)] text-[var(--color-accent)]">
                      使用中
                    </span>
                  )}
                  <HealthBadge item={item} />
                </div>
                <p className="text-[11px] text-[var(--color-text-tertiary)] truncate mt-0.5">
                  {item.model} · {hostOf(item.base_url)} · {item.api_key_masked}
                </p>
              </div>

              <div className="flex items-center gap-1 shrink-0">
                {!item.is_active && (
                  <button
                    onClick={() => void handleActivate(item)}
                    disabled={busyId === item.id}
                    className="px-2 py-1 text-[11px] rounded text-[var(--color-accent)] hover:bg-[var(--color-accent-bg)] disabled:opacity-40"
                  >
                    使用
                  </button>
                )}
                <button
                  onClick={() => void handleTestSaved(item)}
                  disabled={busyId === item.id}
                  className="px-2 py-1 text-[11px] rounded text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)] disabled:opacity-40"
                >
                  {busyId === item.id ? <Loader2 size={12} className="animate-spin" /> : '测试'}
                </button>
                <button
                  onClick={() => openEdit(item)}
                  className="p-1 rounded text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-tertiary)]"
                  title="编辑"
                >
                  <Pencil size={13} />
                </button>
                <button
                  onClick={() => void handleDelete(item)}
                  disabled={busyId === item.id}
                  className="p-1 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)] disabled:opacity-40"
                  title="删除"
                >
                  <Trash2 size={13} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {editing !== null && (
        <div className="border-t border-[var(--color-divider)] pt-4 space-y-3">
          <p className="text-xs font-medium text-[var(--color-text)]">
            {editing === 'new' ? '新增配置' : '编辑配置'}
          </p>

          <div className="grid grid-cols-1 gap-2">
            <input
              value={form.base_url}
              onChange={(e) => setForm({ ...form, base_url: e.target.value })}
              placeholder="Base URL，例：https://api.example.com/v1"
              className="w-full px-3 py-2 text-xs rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:border-[var(--color-accent)]"
            />
            <input
              value={form.api_key}
              onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              type="password"
              autoComplete="new-password"
              placeholder={editing === 'new' ? 'API Key' : 'API Key（留空表示不修改）'}
              className="w-full px-3 py-2 text-xs rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:border-[var(--color-accent)]"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                value={form.model}
                onChange={(e) => setForm({ ...form, model: e.target.value })}
                placeholder="模型名，例：gpt-4o-mini"
                className="w-full px-3 py-2 text-xs rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:border-[var(--color-accent)]"
              />
              <input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="名称，可留空"
                className="w-full px-3 py-2 text-xs rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] text-[var(--color-text)] placeholder:text-[var(--color-text-placeholder)] focus:outline-none focus:border-[var(--color-accent)]"
              />
            </div>
          </div>

          <button
            onClick={() => setAdvanced(!advanced)}
            className="flex items-center gap-1 text-[11px] text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]"
          >
            {advanced ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            高级
          </button>

          {advanced && (
            <div className="space-y-1.5 pl-4">
              <label className="flex items-center gap-2 text-[11px] text-[var(--color-text-secondary)]">
                <input
                  type="checkbox"
                  checked={form.send_thinking}
                  onChange={(e) => setForm({ ...form, send_thinking: e.target.checked })}
                />
                发送 enable_thinking 参数
              </label>
              {form.send_thinking && (
                <label className="flex items-center gap-2 text-[11px] text-[var(--color-text-secondary)] pl-5">
                  <input
                    type="checkbox"
                    checked={form.thinking}
                    onChange={(e) => setForm({ ...form, thinking: e.target.checked })}
                  />
                  开启思考
                </label>
              )}
              <label className="flex items-center gap-2 text-[11px] text-[var(--color-text-secondary)]">
                <input
                  type="checkbox"
                  checked={form.send_sampling}
                  onChange={(e) => setForm({ ...form, send_sampling: e.target.checked })}
                />
                发送采样参数（temperature / seed）
              </label>
              <p className="text-[11px] text-[var(--color-text-tertiary)]">
                网关报参数错误时，把对应的关掉。
              </p>
            </div>
          )}

          {testResult && (
            <p
              className={`text-[11px] flex items-center gap-1 ${
                testResult.health === 'ok'
                  ? 'text-[var(--color-success)]'
                  : 'text-[var(--color-danger)]'
              }`}
            >
              {testResult.health === 'ok' && <Check size={12} />}
              {testResult.detail}
            </p>
          )}

          <div className="flex items-center gap-2 pt-1">
            {editing === 'new' && (
              <button
                onClick={() => void handleTestDraft()}
                disabled={busyId === -1}
                className="px-3 py-1.5 text-xs rounded-md border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)] disabled:opacity-40"
              >
                {busyId === -1 ? '测试中…' : '测试连接'}
              </button>
            )}
            <button
              onClick={() => void handleSave()}
              disabled={saving}
              className="px-3 py-1.5 text-xs rounded-md bg-[var(--color-accent)] text-white hover:opacity-90 disabled:opacity-40"
            >
              {saving ? '保存中…' : '保存'}
            </button>
            <button
              onClick={() => { setEditing(null); setTestResult(null) }}
              className="px-3 py-1.5 text-xs rounded-md text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-secondary)]"
            >
              取消
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
