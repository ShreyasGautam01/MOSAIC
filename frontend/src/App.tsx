import { useEffect, useState } from 'react';
import {
  Activity, Archive, BookOpen, BrainCircuit, CheckCircle2, ChevronRight,
  CircleAlert, Copy, FileText, FolderOpen, Gauge, MessageSquare, RefreshCw,
  Search, ShieldCheck, Sparkles, Upload, Workflow,
} from 'lucide-react';

type Conversation = {
  id: string; provider: string; title: string; imported_at: string; message_count: number;
};
type Knowledge = {
  id: string; kind: string; scope: string; canonical_text: string; description: string;
  status: string; interpretation_class: string; support_level: string; evidence_count: number; version: number;
};
type Health = { status: string; version: string; local_model_configured: boolean };
type SemanticEvidence = {
  source_type: 'message' | 'attachment_text' | 'experiment_result';
  stance: string;
  message_id?: string | null;
  attachment_asset_id?: string | null;
  attachment_extraction_id?: string | null;
  experiment_run_id?: string | null;
  exact_span?: string | null;
  note?: string;
};
type EpisodeAnalysis = {
  episode_summary: string;
  intent_summary: string;
  topic_labels: string[];
  interaction_observations: Array<{
    event_type: string; actor_role: string; intent: string; summary: string;
    question_category?: string | null; interpretation_class: string; source_message_ids: string[];
  }>;
  assertions: Array<{
    assertion_text: string; speaker_role: string; speech_act: string;
    interpretation_class: string; evidence: SemanticEvidence[];
  }>;
  reasoning_observations: Array<{
    behaviour: string; actor_role: string; observation: string;
    interpretation_class: string; outcome_assessment: string; evidence: SemanticEvidence[];
  }>;
  decisions: Array<{
    decision_text: string; decision_maker_role: string; state: string;
    alternatives: string[]; rationale: string; evidence: SemanticEvidence[];
  }>;
  knowledge_items: Array<{
    kind: string; scope: string; canonical_text: string; description: string;
    interpretation_class: string; source_message_ids: string[]; exact_span?: string | null;
  }>;
  open_questions: Array<{
    question_text: string; interpretation_class: string; source_message_ids: string[];
  }>;
  limitations: string[];
};
type EpisodePreviewResponse = {
  conversation_id: string; episode_no: number; analysis_provider: string;
  preview_only: boolean; persisted?: boolean; semantic_run_id?: string;
  candidate_knowledge_count?: number; semantic_observation_count?: number;
  semantic_evidence_count?: number; idempotent_replay?: boolean;
  analysis: EpisodeAnalysis;
  redaction_report: {
    redactions_count: number;
    detected_secret_types: string[];
    attachment_count?: number;
    attachment_characters?: number;
    attachment_redactions_count?: number;
    attachment_source_report?: {
      reference_count: number;
      included_asset_count: number;
      excluded_reference_count: number;
      excluded_reasons: Record<string, number>;
      extractor_name: string | null;
      extractor_version: string | null;
    };
  };
  notice: string;
};
type ProviderPolicy = {
  provider: string; policy_status: string; policy_url: string | null;
  policy_version: string | null; reviewed_at: string | null; notes: string;
  allow_store?: boolean; allow_index?: boolean; allow_attachment_index?: boolean; allow_derive?: boolean;
  allow_strategy_analysis?: boolean; allow_cross_provider_transfer?: boolean;
};
type Tab = 'overview' | 'imports' | 'conversations' | 'knowledge' | 'settings';
const API = 'http://127.0.0.1:8765/api/v1';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body as T;
}

export default function App() {
  const [tab, setTab] = useState<Tab>('overview');
  const [health, setHealth] = useState<Health | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [knowledge, setKnowledge] = useState<Knowledge[]>([]);
  const [providerPolicies, setProviderPolicies] = useState<ProviderPolicy[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [conversationReport, setConversationReport] = useState<any | null>(null);
  const [episodeNumber, setEpisodeNumber] = useState(1);
  const [episodePreview, setEpisodePreview] = useState<EpisodePreviewResponse | null>(null);
  const [episodeIdempotencyKey, setEpisodeIdempotencyKey] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [searchResults, setSearchResults] = useState<any[]>([]);
  const [attachmentSearchResults, setAttachmentSearchResults] = useState<any[]>([]);
  const [attachmentDetail, setAttachmentDetail] = useState<any | null>(null);
  const [attachmentDetailBusy, setAttachmentDetailBusy] = useState(false);
  const [searchMode, setSearchMode] = useState<'messages' | 'attachments'>('messages');
  const [searchSubmitted, setSearchSubmitted] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [confirmStore, setConfirmStore] = useState(false);
  const [allowIndex, setAllowIndex] = useState(false);
  const [allowAnalysis, setAllowAnalysis] = useState(false);
  const [allowStrategies, setAllowStrategies] = useState(false);
  const [allowTransfer, setAllowTransfer] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [analysisPacket, setAnalysisPacket] = useState('');
  const [analysisHandoffId, setAnalysisHandoffId] = useState('');
  const [analysisJsonText, setAnalysisJsonText] = useState('');
  const [analysisStorageConfirmed, setAnalysisStorageConfirmed] = useState(false);
  const [analysisManualConfirmed, setAnalysisManualConfirmed] = useState(false);
  const [destination, setDestination] = useState('chatgpt');
  const [policyProvider, setPolicyProvider] = useState('chatgpt');
  const [policyUrl, setPolicyUrl] = useState('');
  const [policyVersion, setPolicyVersion] = useState('');
  const [policyStatus, setPolicyStatus] = useState('allowed_with_conditions');
  const [policyNotes, setPolicyNotes] = useState('');
  const [policyAcknowledged, setPolicyAcknowledged] = useState(false);

  const refresh = async () => {
    const [h, c, k, p] = await Promise.all([
      request<Health>('/health'), request<Conversation[]>('/conversations'),
      request<Knowledge[]>('/knowledge'), request<ProviderPolicy[]>('/settings/providers'),
    ]);
    setHealth(h); setConversations(c); setKnowledge(k); setProviderPolicies(p);
  };
  useEffect(() => { refresh().catch((e) => setError(e.message)); }, []);

  const reviewProviderPolicy = async () => {
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await request<ProviderPolicy>(`/settings/providers/${encodeURIComponent(policyProvider)}/policy-review`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          policy_url: policyUrl, policy_version: policyVersion, policy_status: policyStatus,
          notes: policyNotes, user_acknowledged: policyAcknowledged,
        }),
      });
      setNotice(`Recorded your ${result.policy_status} policy review for ${result.provider}. This is your attestation, not a Mosaic legal determination.`);
      setPolicyAcknowledged(false);
      await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const openConversation = async (id: string) => {
    setSelected(id); setDetail(null); setConversationReport(null); setEpisodePreview(null); setEpisodeNumber(1); setEpisodeIdempotencyKey(null);
    setAnalysisPacket(''); setAnalysisHandoffId(''); setAnalysisJsonText('');
    setAnalysisStorageConfirmed(false); setAnalysisManualConfirmed(false); setError('');
    try {
      const [conversation, report] = await Promise.all([
        request<any>(`/conversations/${id}`),
        request<any>(`/conversations/${id}/report`),
      ]);
      setDetail(conversation);
      setConversationReport(report);
      setEpisodeNumber(report.episodes?.[0]?.episode_no ?? 1); setEpisodeIdempotencyKey(null);
    } catch (e) { setError((e as Error).message); }
  };

  const openAttachment = async (assetId: string) => {
    setAttachmentDetail(null); setAttachmentDetailBusy(true); setError('');
    try { setAttachmentDetail(await request<any>(`/attachments/${assetId}`)); }
    catch (e) { setError((e as Error).message); }
    finally { setAttachmentDetailBusy(false); }
  };

  const upload = async () => {
    if (!file) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('confirm_local_storage', String(confirmStore));
      form.append('enable_local_indexing', String(allowIndex));
      form.append('enable_semantic_analysis', String(allowAnalysis));
      form.append('enable_strategy_analysis', String(allowStrategies));
      form.append('enable_cross_provider_transfer', String(allowTransfer));
      const result = await request<any>('/imports', { method: 'POST', body: form });
      setNotice(result.duplicate ? 'This archive was already imported.' :
        `Imported ${result.conversation_count} conversations and ${result.message_count} messages.`);
      setFile(null);
      await refresh(); setTab('conversations');
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const search = async () => {
    if (!query.trim()) {
      setSearchResults([]); setAttachmentSearchResults([]); setSearchSubmitted(false); return;
    }
    setError('');
    try {
      if (searchMode === 'attachments') {
        setAttachmentSearchResults(await request<any[]>(`/search/attachments?q=${encodeURIComponent(query)}`));
        setSearchResults([]);
      } else {
        setSearchResults(await request<any[]>(`/search?q=${encodeURIComponent(query)}`));
        setAttachmentSearchResults([]);
      }
      setSearchSubmitted(true);
    } catch (e) { setError((e as Error).message); }
  };

  const updateChatGPTIndexPermission = async (enabled: boolean) => {
    const current = providerPolicies.find((item) => item.provider === 'chatgpt');
    setBusy(true); setError(''); setNotice('');
    try {
      await request('/settings/providers/chatgpt/permissions', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          allow_store: Boolean(current?.allow_store),
          allow_index: enabled,
          allow_attachment_index: Boolean(current?.allow_attachment_index),
          allow_derive: Boolean(current?.allow_derive),
          allow_strategy_analysis: Boolean(current?.allow_strategy_analysis),
          allow_cross_provider_transfer: Boolean(current?.allow_cross_provider_transfer),
        }),
      });
      setNotice(enabled
        ? 'ChatGPT message and knowledge indexing enabled. Existing and future ChatGPT message and searchable knowledge text may be indexed locally.'
        : 'ChatGPT message and knowledge full-text indexing disabled. Those indexes were cleared; attachment indexing is unchanged.');
      await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const updateChatGPTAttachmentIndexPermission = async (enabled: boolean) => {
    const current = providerPolicies.find((item) => item.provider === 'chatgpt');
    setBusy(true); setError(''); setNotice('');
    try {
      await request('/settings/providers/chatgpt/permissions', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          allow_store: Boolean(current?.allow_store),
          allow_index: Boolean(current?.allow_index),
          allow_attachment_index: enabled,
          allow_derive: Boolean(current?.allow_derive),
          allow_strategy_analysis: Boolean(current?.allow_strategy_analysis),
          allow_cross_provider_transfer: Boolean(current?.allow_cross_provider_transfer),
        }),
      });
      setNotice(enabled
        ? 'ChatGPT attachment text indexing enabled. Only extracted attachment text is added to the local attachment search index.'
        : 'ChatGPT attachment text indexing disabled. Attachment full-text index entries were cleared.');
      await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const prepareAnalysis = async () => {
    if (!selected) return;
    setBusy(true); setError('');
    try {
      const result = await request<any>(`/conversations/${selected}/analysis-packet`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ destination_provider: destination, include_strategies: allowStrategies }),
      });
      setAnalysisPacket(result.prompt); setAnalysisHandoffId(result.handoff_id); setAnalysisJsonText(''); setAnalysisStorageConfirmed(false); setAnalysisManualConfirmed(false);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const copyPacket = async () => {
    try { await navigator.clipboard.writeText(analysisPacket); setNotice('Analysis prompt copied. Review it before pasting into the selected AI.'); }
    catch { setError('Clipboard access is unavailable. Select and copy the prompt manually.'); }
  };

  const analyseEpisodePreview = async () => {
    if (!selected || !episodeNumber) return;
    setBusy(true); setError(''); setNotice(''); setEpisodePreview(null);
    try {
      const result = await request<any>(
        `/conversations/${selected}/episodes/${episodeNumber}/analysis-preview`,
        { method: 'POST' },
      );
      setEpisodePreview(result);
      setNotice(`Episode ${episodeNumber} analysis passed source validation. This preview has not been saved.`);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const analyseAndSaveEpisode = async () => {
    if (!selected || !episodeNumber) return;
    setBusy(true); setError(''); setNotice(''); setEpisodePreview(null);
    try {
      const idempotencyKey = episodeIdempotencyKey || crypto.randomUUID();
      setEpisodeIdempotencyKey(idempotencyKey);
      const result = await request<EpisodePreviewResponse>(
        `/conversations/${selected}/episodes/${episodeNumber}/analysis`,
        {
          method: 'POST',
          headers: { 'Idempotency-Key': idempotencyKey },
        },
      );
      setEpisodePreview(result);
      setEpisodeIdempotencyKey(null);
      setNotice(
        `Saved ${result.candidate_knowledge_count || 0} knowledge candidates and ${result.semantic_observation_count || 0} attributed observations. Review knowledge candidates in the Knowledge workspace.`,
      );
      try { await refresh(); } catch {
        setNotice('Analysis was saved. The workspace summary could not refresh; reopen the conversation to reload it.');
      }
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const analyseLocal = async () => {
    if (!selected) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await request<any>(`/conversations/${selected}/analyse-local`, { method: 'POST' });
      setNotice(`${result.created.length} local analysis candidates created. Review them in Knowledge.`);
      await refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const importAnalysis = async () => {
    if (!selected || !analysisJsonText.trim() || !analysisHandoffId) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const parsed = JSON.parse(analysisJsonText);
      const result = await request<any>(`/conversations/${selected}/analysis`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ handoff_id: analysisHandoffId, confirm_local_storage: analysisStorageConfirmed, confirm_manual_authorship: analysisManualConfirmed, analysis: parsed }),
      });
      setNotice(`${result.created.length} knowledge candidates saved. Review them in the Knowledge workspace.`);
      setAnalysisJsonText(''); setAnalysisPacket(''); setAnalysisHandoffId(''); setAnalysisStorageConfirmed(false); setAnalysisManualConfirmed(false); await refresh();
    } catch (e) { setError(/JSON|Unexpected token|position/i.test((e as Error).message) ? `Analysis response could not be parsed: ${(e as Error).message}` : (e as Error).message); }
    finally { setBusy(false); }
  };

  const reviewItem = async (id: string, decision: 'confirm' | 'reject') => {
    setError(''); setNotice('');
    try {
      const result = await request<any>(`/knowledge/${id}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, rationale: '' }),
      });
      setNotice(`Knowledge ${decision === 'confirm' ? 'confirmed by you' : 'rejected'}; status: ${result.status}.`);
      await refresh();
    } catch (e) { setError((e as Error).message); }
  };

  const tabs: { id: Tab; label: string; icon: typeof Activity }[] = [
    { id: 'overview', label: 'Overview', icon: Gauge }, { id: 'imports', label: 'Import', icon: Archive },
    { id: 'conversations', label: 'Conversations', icon: MessageSquare },
    { id: 'knowledge', label: 'Knowledge', icon: BookOpen },
    { id: 'settings', label: 'Settings', icon: ShieldCheck },
  ];

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><BrainCircuit size={22}/></div><div><strong>MOSAIC</strong><span>Conversation intelligence</span></div></div>
      <div className="nav-label">WORKSPACE</div>
      <nav>{tabs.map(({ id, label, icon: Icon }) => <button key={id} className={`nav-item ${tab === id ? 'active' : ''}`} onClick={() => setTab(id)}><Icon size={17}/>{label}{id === 'conversations' && <span className="nav-count">{conversations.length}</span>}</button>)}</nav>
      <div className="sidebar-bottom">
        <div className="status-card"><div className="status-head"><span className={`status-dot ${health?.status === 'ok' ? 'online' : ''}`}/><b>{health?.status === 'ok' ? 'Local engine online' : 'Connecting'}</b></div><p>Data stays on this device. Provider pages are never read automatically.</p><span className="version">Mosaic {health?.version || '—'}</span></div>
      </div>
    </aside>
    <main className="main-content">
      <header className="topbar"><div><span className="breadcrumb">Personal workspace</span><ChevronRight size={14}/><strong>{tabs.find((t) => t.id === tab)?.label}</strong></div><div className="top-actions"><span className="local-pill"><ShieldCheck size={14}/> Local-first</span><button className="icon-button" title="Refresh" onClick={() => refresh().catch((e) => setError(e.message))}><RefreshCw size={16}/></button></div></header>
      <div className="page-content">
        {error && <div className="alert error"><CircleAlert size={17}/><span>{error}</span><button onClick={() => setError('')}>Dismiss</button></div>}
        {notice && <div className="alert success"><CheckCircle2 size={17}/><span>{notice}</span><button onClick={() => setNotice('')}>Dismiss</button></div>}
        {tab === 'overview' && <>
          <div className="welcome-row"><div><div className="eyebrow">YOUR INDEPENDENT KNOWLEDGE LAYER</div><h1>Good to see you.</h1><p>Bring your AI conversations together. Keep the knowledge, decisions and methods that matter.</p></div><button className="primary" onClick={() => setTab('imports')}><Upload size={16}/> Import conversations</button></div>
          <section className="stats-grid"><Stat icon={Archive} label="Imported conversations" value={conversations.length}/><Stat icon={MessageSquare} label="Messages indexed" value={conversations.reduce((n, c) => n + c.message_count, 0)}/><Stat icon={BookOpen} label="Knowledge candidates" value={knowledge.length}/><Stat icon={Sparkles} label="Local model" value={health?.local_model_configured ? 'Configured' : 'Optional'}/></section>
          <div className="section-heading"><div><h2>Recent conversations</h2><p>Your source history, preserved and searchable.</p></div><button className="text-button" onClick={() => setTab('conversations')}>View all <ChevronRight size={15}/></button></div>
          <ConversationList conversations={conversations.slice(0, 5)} onSelect={openConversation}/>
          <div className="callout"><div className="callout-icon"><Workflow size={20}/></div><div><b>From conversation to reusable knowledge</b><p>Import a transcript, review its source-linked insights, and prepare a context handoff for another AI. Nothing is promoted automatically.</p></div></div>
        </>}
        {tab === 'imports' && <>
          <div className="page-title"><div className="eyebrow">SOURCE INTAKE</div><h1>Import conversations</h1><p>Start with an official export archive or a pasted transcript.</p></div>
          <div className="import-layout"><section className="panel upload-panel"><div className="panel-title"><div className="panel-icon"><FolderOpen size={19}/></div><div><h2>Choose a source file</h2><p>ChatGPT ZIP / JSON, TXT or Markdown</p></div></div>
            <label className="dropzone"><input type="file" accept=".zip,.json,.txt,.md" onChange={(e) => setFile(e.target.files?.[0] || null)}/><Upload size={26}/><b>{file ? file.name : 'Choose a file to import'}</b><span>{file ? `${(file.size / 1024 / 1024).toFixed(2)} MB` : 'or drag it here · maximum 100 MB'}</span></label>
            <div className="permission-title">Local data permissions</div>
            <Check checked={confirmStore} onChange={setConfirmStore} title="Store the original archive locally" desc="Mosaic will retain the original source file and parsed messages on this device."/>
            <Check checked={allowIndex} onChange={setAllowIndex} title="Index messages for local search" desc="Message text will be added to the local SQLite full-text index."/>
            <Check checked={allowAnalysis} onChange={setAllowAnalysis} title="Allow semantic analysis of this source" desc="Enables user-mediated or local-model extraction into candidate knowledge items."/>
            <Check checked={allowStrategies} onChange={setAllowStrategies} title="Allow observable strategy analysis" desc="Permits analysis of visible problem-solving behaviours, not hidden chain-of-thought."/>
            <Check checked={allowTransfer} onChange={setAllowTransfer} title="Allow cross-provider context transfer" desc="Permits selected source-derived material to be included in a handoff to another provider."/>
            <div className="policy-note"><ShieldCheck size={16}/><span>Indexing is optional. Cross-provider handoffs additionally require a recorded review of both providers in Settings. Mosaic records your attestation; it does not provide legal advice.</span></div>
            <button className="primary full" disabled={!file || !confirmStore || busy} onClick={upload}>{busy ? 'Importing…' : 'Import and index source'} <ChevronRight size={16}/></button>
          </section><aside className="panel info-panel"><h3>Supported in this build</h3><div className="provider-row"><span className="provider-logo openai">C</span><div><b>ChatGPT</b><small>Official ZIP / conversations.json</small></div><span className="supported">Available</span></div><div className="provider-row"><span className="provider-logo manual">TXT</span><div><b>Manual transcript</b><small>TXT / Markdown with speaker labels</small></div><span className="supported">Available</span></div><div className="provider-row muted"><span className="provider-logo">Cl</span><div><b>Claude</b><small>Fixture-verified adapter pending</small></div><span className="pending">Planned</span></div><div className="provider-row muted"><span className="provider-logo">G</span><div><b>Gemini</b><small>Takeout adapter pending</small></div><span className="pending">Planned</span></div><div className="divider"/><h3>Import safety</h3><ul className="safety-list"><li>Archives are inspected without extracting files.</li><li>Path traversal, symbolic links and decompression bombs are rejected.</li><li>Original sources are content-addressed and deduplicated.</li><li>Unsupported structures fail visibly; no silent data loss.</li></ul></aside></div>
        </>}
        {tab === 'conversations' && <>
          <div className="page-title"><div className="eyebrow">SOURCE LIBRARY</div><h1>Conversations</h1><p>Search original messages and open their source context.</p></div>
          <div className="searchbar"><Search size={17}/><input value={query} onChange={(e) => {setQuery(e.target.value);setSearchSubmitted(false);}} onKeyDown={(e) => e.key === 'Enter' && search()} placeholder={searchMode === 'messages' ? "Search original messages…" : "Search extracted attachment text…"}/><button onClick={search}>Search</button></div>
          <div className="search-modes" role="group" aria-label="Search source">
            <button className={searchMode === 'messages' ? 'active' : ''} onClick={() => {setSearchMode('messages');setSearchResults([]);setAttachmentSearchResults([]);setSearchSubmitted(false);}}>Messages</button>
            <button className={searchMode === 'attachments' ? 'active' : ''} onClick={() => {setSearchMode('attachments');setSearchResults([]);setAttachmentSearchResults([]);setSearchSubmitted(false);}}>Attachments</button>
          </div>
          {searchMode === 'attachments' && !providerPolicies.find((item) => item.provider === 'chatgpt')?.allow_attachment_index && <div className="search-permission-note"><ShieldCheck size={16}/><span>Attachment search is disabled until ChatGPT attachment text indexing is enabled. This permission is separate from message and knowledge indexing.</span><button className="text-button" onClick={() => setTab('settings')}>Open Settings</button></div>}
          {searchSubmitted && searchMode === 'messages' && <div className="search-results"><div className="subheading">Message results · {searchResults.length}</div>{searchResults.length ? searchResults.map((result) => <button className="search-result" key={result.message_id} onClick={() => openConversation(result.conversation_id)}><span className="result-role">{result.role}</span><span><b>{result.title}</b><small>{result.excerpt}</small></span></button>) : <p className="search-empty">No matching messages.</p>}</div>}
          {searchSubmitted && searchMode === 'attachments' && <div className="search-results"><div className="subheading">Attachment results · {attachmentSearchResults.length}</div>{attachmentSearchResults.length ? attachmentSearchResults.map((result) => <button className="attachment-search-result" key={result.asset_id} onClick={() => openAttachment(result.asset_id)}><div className="attachment-search-icon"><FileText size={17}/></div><div className="attachment-search-main"><b>{result.file_name || result.archive_path}</b><small>{result.file_extension} · {(result.byte_size / 1024).toFixed(1)} KB · {result.source_filename || 'ChatGPT archive'}</small><p>{result.excerpt}</p><span className="attachment-open-hint">Open attachment details <ChevronRight size={12}/></span></div></button>) : <p className="search-empty">No matching extracted attachments. Check that the archive has been catalogued, text extraction has completed, and ChatGPT attachment indexing is enabled.</p>}</div>}
          <div className="library-layout"><div><ConversationList conversations={conversations} onSelect={openConversation} selected={selected}/></div>{detail ? <section className="panel detail-panel"><div className="detail-heading"><div><div className="eyebrow">{detail.provider}</div><h2>{detail.title}</h2><p>{detail.messages.length} messages · source preserved</p></div><button className="icon-button" onClick={() => {setDetail(null);setSelected(null);setConversationReport(null);setEpisodePreview(null);setEpisodeNumber(1);setEpisodeIdempotencyKey(null);setEpisodeIdempotencyKey(null);setAnalysisPacket('');setAnalysisHandoffId('');setAnalysisJsonText('');setAnalysisManualConfirmed(false);setAnalysisStorageConfirmed(false);}}>×</button></div><div className="message-list">{detail.messages.map((message: any) => <div id={`message-${message.id}`} className={`message message-${message.role}`} key={message.id}><div className="message-meta"><span>{message.role}</span><code>#{message.sequence_no}</code></div><p>{message.content_text || `[${message.modality} content not decoded]`}</p><code className="message-id">{message.id}</code></div>)}</div><div className="handoff-tools">{health?.local_model_configured && <div className="episode-analysis-tools"><label>Episode to analyse<select aria-label="Episode to analyse" value={episodeNumber} onChange={(e) => {setEpisodeNumber(Number(e.target.value)); setEpisodePreview(null); setEpisodeIdempotencyKey(null);}}>{(conversationReport?.episodes || []).map((episode: any) => <option key={episode.episode_no} value={episode.episode_no}>Episode {episode.episode_no} · {episode.title}</option>)}</select></label><div className="episode-analysis-actions"><button className="secondary" disabled={busy || !(conversationReport?.episodes?.length)} onClick={analyseEpisodePreview}><BrainCircuit size={15}/> Preview episode</button><button className="primary" disabled={busy || !(conversationReport?.episodes?.length)} onClick={analyseAndSaveEpisode}><CheckCircle2 size={15}/> Analyse &amp; save candidates</button></div><small>Uses the current deterministic episode slice. Segmentation is not yet semantic. Preview does not save; Analyse and save stores validated output as reviewable candidates.</small>{episodePreview && <EpisodePreviewPanel result={episodePreview}/>}</div>} {health?.local_model_configured && <button className="secondary" disabled={busy} onClick={analyseLocal}><BrainCircuit size={15}/> Analyse whole conversation</button>}<label>Analysis destination<select value={destination} onChange={(e) => {setDestination(e.target.value); setAnalysisPacket(''); setAnalysisHandoffId(''); setAnalysisJsonText(''); setAnalysisStorageConfirmed(false); setAnalysisManualConfirmed(false);}}><option value="manual">Manual analysis</option><option value="chatgpt">ChatGPT</option><option value="claude">Claude</option><option value="gemini">Gemini</option></select></label><button className="secondary" disabled={busy} onClick={prepareAnalysis}><Sparkles size={15}/> Prepare analysis prompt</button>{analysisPacket && <div className="packet-box"><div className="packet-head"><b>Source-grounded analysis prompt</b><button className="text-button" onClick={copyPacket}><Copy size={14}/> Copy</button></div><textarea readOnly value={analysisPacket}/><small>Handoff expires after 24 hours and can be used once. Review the prompt before transferring it. Cross-provider use requires source and destination policy review.</small><div className="packet-head response-heading"><b>Paste the model's JSON response</b></div><textarea className="response-input" value={analysisJsonText} onChange={(e) => setAnalysisJsonText(e.target.value)} placeholder={`{
  "summary": "...",
  "items": []
}`}/>{destination === 'manual' ? <label className="response-consent"><input type="checkbox" checked={analysisManualConfirmed} onChange={(e) => setAnalysisManualConfirmed(e.target.checked)}/> I confirm that I authored this analysis myself; it was not generated by another AI service.</label> : <label className="response-consent"><input type="checkbox" checked={analysisStorageConfirmed} onChange={(e) => setAnalysisStorageConfirmed(e.target.checked)}/> I confirm that Mosaic may store this returned analysis locally.</label>}<button className="secondary" disabled={busy || !analysisJsonText.trim() || !analysisHandoffId || (destination === 'manual' ? !analysisManualConfirmed : !analysisStorageConfirmed)} onClick={importAnalysis}>Import as candidate knowledge</button></div>}</div></section> : <div className="empty-detail"><FileText size={28}/><b>Select a conversation</b><span>Open a source to inspect messages and prepare its analysis prompt.</span></div>}</div>
        </>}
        {tab === 'knowledge' && <>
          <div className="page-title"><div className="eyebrow">SEMANTIC KNOWLEDGE</div><h1>Knowledge library</h1><p>Extracted items remain candidates until you review and promote them.</p></div>
          <div className="knowledge-notice"><ShieldCheck size={17}/><span>Evidence-backed does not mean universally true. Every item retains its source messages and current review status.</span></div>
          {knowledge.length ? <div className="knowledge-grid">{knowledge.map((item) => <article className="panel knowledge-card" key={item.id}><div className="knowledge-top"><span className="kind-tag">{item.kind.replace('_', ' ')}</span><span className="candidate-tag">{item.status}</span></div><h3>{item.canonical_text}</h3><p>{item.description || 'No additional description.'}</p><div className="knowledge-meta"><span>{item.scope} scope</span><span>{item.interpretation_class}</span><span>{item.evidence_count} sources</span><span>v{item.version}</span></div>{item.status === 'candidate' && <div className="review-actions"><button className="review-confirm" onClick={() => reviewItem(item.id, 'confirm')}>Confirm</button><button className="review-reject" onClick={() => reviewItem(item.id, 'reject')}>Reject</button></div>}</article>)}</div> : <div className="empty-state"><BookOpen size={30}/><h3>No knowledge items yet</h3><p>Import a conversation, enable semantic analysis, and submit a source-grounded analysis result.</p></div>}
        </>}
        {tab === 'settings' && <>
          <div className="page-title"><div className="eyebrow">PRIVACY & GOVERNANCE</div><h1>Provider policy reviews</h1><p>Record your review of the provider terms relevant to the operations you intend to perform.</p></div>
          <div className="knowledge-notice"><ShieldCheck size={17}/><span>Mosaic records your attestation and the policy reference. It does not interpret provider terms or provide legal advice. Unreviewed, restricted, and prohibited providers cannot participate in cross-provider handoffs.</span></div>
          <section className="panel indexing-settings">
            <div className="panel-title"><div className="panel-icon"><Search size={19}/></div><div><h2>Local full-text indexing</h2><p>Choose independently which ChatGPT text collections can be searched locally.</p></div></div>
            <Check
              checked={Boolean(providerPolicies.find((item) => item.provider === 'chatgpt')?.allow_index)}
              onChange={updateChatGPTIndexPermission}
              title="Enable ChatGPT message and knowledge indexing"
              desc="Indexes imported conversation messages and searchable knowledge text. It does not index attachment text. Turning it off removes those message and knowledge FTS entries."
            />
            <div className="policy-note"><ShieldCheck size={16}/><span>This permission applies to ChatGPT messages and knowledge text across the workspace. It does not enable embeddings or semantic analysis.</span></div>
            <div className="divider"/>
            <Check
              checked={Boolean(providerPolicies.find((item) => item.provider === 'chatgpt')?.allow_attachment_index)}
              onChange={updateChatGPTAttachmentIndexPermission}
              title="Enable ChatGPT attachment text indexing"
              desc="Indexes extracted text from supported attachment files only. Turning it off removes attachment FTS entries without changing message or knowledge indexing."
            />
            <div className="policy-note"><ShieldCheck size={16}/><span>Off by default. This permission affects only extracted attachment text. Images, audio, video and unsupported files are not indexed by this operation; extracted text remains stored locally when indexing is off.</span></div>
          </section>
          <div className="import-layout">
            <section className="panel upload-panel">
              <div className="panel-title"><div className="panel-icon"><ShieldCheck size={19}/></div><div><h2>Record a policy review</h2><p>Review the provider's current terms independently before enabling transfers.</p></div></div>
              <label className="form-label">Provider<select value={policyProvider} onChange={(e) => setPolicyProvider(e.target.value)}><option value="chatgpt">ChatGPT / OpenAI</option><option value="claude">Claude / Anthropic</option><option value="gemini">Gemini / Google</option><option value="other">Other provider</option></select></label>
              <label className="form-label">Official policy URL<input type="url" value={policyUrl} onChange={(e) => setPolicyUrl(e.target.value)} placeholder="https://provider.example/terms"/></label>
              <label className="form-label">Policy version or review date<input value={policyVersion} onChange={(e) => setPolicyVersion(e.target.value)} placeholder="Terms version or YYYY-MM-DD"/></label>
              <label className="form-label">Your assessment<select value={policyStatus} onChange={(e) => setPolicyStatus(e.target.value)}><option value="allowed_with_conditions">Allowed with conditions</option><option value="restricted">Restricted</option><option value="prohibited">Prohibited</option></select></label>
              <label className="form-label">Conditions, restrictions, or rationale<textarea value={policyNotes} onChange={(e) => setPolicyNotes(e.target.value)} rows={4} placeholder="Record which operations you reviewed and any conditions or limitations."/></label>
              <Check checked={policyAcknowledged} onChange={setPolicyAcknowledged} title="I have reviewed the linked policy for my intended use" desc="I understand Mosaic records my assessment; it does not verify that the assessment is legally correct."/>
              <button className="primary full" disabled={busy || !policyUrl.trim() || !policyVersion.trim() || !policyNotes.trim() || !policyAcknowledged} onClick={reviewProviderPolicy}>{busy ? 'Saving review…' : 'Record policy review'}</button>
            </section>
            <aside className="panel info-panel"><h3>Recorded provider reviews</h3>{providerPolicies.length ? providerPolicies.map((item) => <div className="policy-record" key={item.provider}><div className="knowledge-top"><b>{item.provider}</b><span className={`candidate-tag ${item.policy_status === 'allowed_with_conditions' ? 'candidate-approved' : ''}`}>{item.policy_status.replaceAll('_', ' ')}</span></div><small>{item.policy_version || 'No version recorded'} · {item.reviewed_at ? new Date(item.reviewed_at).toLocaleString() : 'Not reviewed'}</small>{item.policy_url && <a href={item.policy_url} target="_blank" rel="noreferrer">Open recorded policy reference</a>}<p>{item.notes}</p></div>) : <div className="empty-state"><ShieldCheck size={25}/><p>No provider reviews recorded. Cross-provider handoffs remain blocked for external providers.</p></div>}</aside>
          </div>
        </>}
          {attachmentDetailBusy && !attachmentDetail && <div className="attachment-modal-backdrop"><section className="panel attachment-loading-panel"><div className="attachment-detail-heading"><div><div className="eyebrow">ATTACHMENT PROVENANCE</div><h2>Loading attachment details…</h2></div></div><div className="loading-inline">Reading source metadata, extraction and recovered references.</div></section></div>}
          {attachmentDetail && <div className="attachment-modal-backdrop" onClick={() => setAttachmentDetail(null)}>
            <section className="panel attachment-detail-panel" role="dialog" aria-modal="true" aria-label="Attachment details" onClick={(event) => event.stopPropagation()}>
              <div className="attachment-detail-heading">
                <div><div className="eyebrow">ATTACHMENT PROVENANCE</div><h2>{attachmentDetail.asset.original_name || attachmentDetail.asset.archive_path}</h2><p>{attachmentDetail.asset.extension} · {(attachmentDetail.asset.byte_size / 1024).toFixed(1)} KB · {attachmentDetail.is_indexed ? 'Indexed for search' : 'Not indexed'}</p></div>
                <button className="icon-button" aria-label="Close attachment details" onClick={() => setAttachmentDetail(null)}>×</button>
              </div>
              <div className="attachment-detail-section">
                <h3>Original source</h3>
                <dl className="attachment-detail-grid">
                  <div><dt>Archive</dt><dd>{attachmentDetail.asset.source_filename}</dd></div>
                  <div><dt>Archive entry</dt><dd>{attachmentDetail.asset.archive_path}</dd></div>
                  <div><dt>SHA-256</dt><dd><code>{attachmentDetail.asset.sha256}</code></dd></div>
                  <div><dt>Catalog version</dt><dd>{attachmentDetail.asset.catalog_version}</dd></div>
                </dl>
              </div>
              <div className="attachment-detail-section">
                <h3>Text extraction</h3>
                {attachmentDetail.extraction ? <><div className="attachment-detail-status"><span className="candidate-tag">{attachmentDetail.extraction.extraction_status}</span><small>{attachmentDetail.extraction.character_count.toLocaleString()} characters · {attachmentDetail.extraction.extractor_version}{attachmentDetail.extraction.is_truncated ? ' · truncated' : ''}</small></div>{attachmentDetail.extraction.extracted_text ? <pre className="attachment-extracted-text">{attachmentDetail.extraction.extracted_text}</pre> : <p className="search-empty">{attachmentDetail.extraction.error_code || 'No text was produced for this file.'}</p>}</> : <p className="search-empty">No extraction result has been stored for this attachment.</p>}
              </div>
              <div className="attachment-detail-section">
                <h3>Recovered references · {attachmentDetail.references.length}</h3>
                {attachmentDetail.references.length ? attachmentDetail.references.map((reference: any) => <div className="attachment-reference-row" key={reference.id}>
                  <div className="attachment-reference-heading"><b>{reference.reference_type.replace('_', ' ')}</b><span className="candidate-tag">{reference.asset_resolution_status}</span><span className="candidate-tag">{reference.message_resolution_status}</span></div>
                  <small>Source reference: {reference.raw_reference || '—'}{reference.provider_message_id ? ` · message ID ${reference.provider_message_id}` : ''}</small>
                  {reference.conversation_title && <div className="attachment-reference-context"><b>{reference.conversation_title}</b>{reference.message_role && <span>{reference.message_role} · message #{reference.message_sequence_no}</span>}{reference.message_excerpt && <p>{reference.message_excerpt}</p>}{reference.conversation_id && <button className="text-button" onClick={() => {setAttachmentDetail(null);setTab('conversations');void openConversation(reference.conversation_id);}}>Open source conversation <ChevronRight size={13}/></button>}</div>}
                </div>) : <p className="search-empty">No message or library-origin references were recovered for this asset.</p>}
              </div>
              <div className="attachment-detail-section">
                <h3>Library metadata · {attachmentDetail.library_records.length}</h3>
                {attachmentDetail.library_records.length ? attachmentDetail.library_records.map((record: any) => <div className="attachment-reference-row" key={record.id}>
                  <b>{record.file_name || record.provider_file_id || 'Library record'}</b><small>{record.library_artifact_type || 'Unspecified type'} · {record.content_backing_kind || 'Unknown backing'} · {record.is_visible === null ? 'Visibility unknown' : record.is_visible ? 'Visible' : 'Hidden'} · {record.asset_match_status}</small>
                  <small>Origin thread: {record.origination_thread_id || '—'} · origin message: {record.origination_message_id || '—'}</small>
                </div>) : <p className="search-empty">No matching library metadata record.</p>}
              </div>
              {attachmentDetailBusy && <div className="loading-inline">Loading attachment…</div>}
            </section>
          </div>}
      </div>
    </main>
  </div>;
}

function EpisodePreviewPanel({ result }: { result: EpisodePreviewResponse }) {
  const analysis = result.analysis;
  const attachmentReport = result.redaction_report.attachment_source_report;
  const includedAttachments = result.redaction_report.attachment_count ?? 0;
  const excludedAttachments = attachmentReport?.excluded_reference_count ?? 0;
  const sourceLinks = (ids: string[]) => (
    <div className="semantic-source-links">
      {ids.map((id) => <a key={id} href={`#message-${id}`}>Open source <code>{id.slice(0, 12)}</code></a>)}
    </div>
  );
  const evidenceLinks = (items: SemanticEvidence[]) => (
    <div className="semantic-evidence">
      {items.map((item, index) => <div className="semantic-evidence-row" key={`${item.source_type}-${item.message_id || item.attachment_asset_id || item.experiment_run_id}-${index}`}>
        <span className="semantic-evidence-type">{item.stance.replaceAll('_', ' ')}</span>
        {item.message_id
          ? <a href={`#message-${item.message_id}`}>Message <code>{item.message_id.slice(0, 12)}</code></a>
          : <span>{item.source_type === 'attachment_text'
            ? `Attachment ${(item.attachment_asset_id || '').slice(0, 12)} · extraction ${(item.attachment_extraction_id || '').slice(0, 12)}`
            : `Experiment ${(item.experiment_run_id || '').slice(0, 12)}`}</span>}
        {item.exact_span && <blockquote>{item.exact_span}</blockquote>}
      </div>)}
    </div>
  );
  return <section className="semantic-preview" aria-label="Validated episode analysis preview">
    <div className="semantic-preview-header">
      <div><span className="semantic-preview-kicker">LOCAL ANALYSIS · EPISODE {result.episode_no}</span><h3>Semantic interpretation</h3></div>
      <span className={`semantic-preview-status ${result.persisted ? 'is-saved' : ''}`}>{result.persisted ? 'Saved as candidates' : 'Validated · not saved'}</span>
    </div>
    <p className="semantic-preview-summary">{analysis.episode_summary}</p>
    <small className="semantic-attachment-source-note">
      {includedAttachments > 0
        ? `${includedAttachments} extracted attachment${includedAttachments === 1 ? '' : 's'} included`
        : 'No extracted attachment text was included'}
      {excludedAttachments > 0
        ? ` · ${excludedAttachments} attachment reference${excludedAttachments === 1 ? '' : 's'} excluded`
        : ''}
    </small>
    {analysis.intent_summary && <div className="semantic-preview-intent"><b>Intent</b><p>{analysis.intent_summary}</p></div>}
    {analysis.topic_labels.length > 0 && <div className="semantic-topic-list">{analysis.topic_labels.map((topic) => <span key={topic}>{topic}</span>)}</div>}

    {analysis.interaction_observations.length > 0 && <section className="semantic-preview-section">
      <h4>Interaction events <span>{analysis.interaction_observations.length}</span></h4>
      {analysis.interaction_observations.map((item, index) => <article className="semantic-observation" key={index}>
        <div className="semantic-observation-meta"><span>{item.event_type.replaceAll('_', ' ')}</span><span>{item.actor_role}</span>{item.question_category && <span>{item.question_category}</span>}</div>
        <p>{item.summary}</p>
        {item.intent && <small>Intent: {item.intent}</small>}
        <small>{item.interpretation_class} interpretation</small>
        {sourceLinks(item.source_message_ids)}
      </article>)}
    </section>}

    {analysis.assertions.length > 0 && <section className="semantic-preview-section">
      <h4>Attributed assertions <span>{analysis.assertions.length}</span></h4>
      {analysis.assertions.map((item, index) => <article className="semantic-observation" key={index}>
        <p>{item.assertion_text}</p>
        <div className="semantic-observation-meta"><span>{item.speaker_role}</span><span>{item.speech_act}</span><span>{item.interpretation_class}</span></div>
        {evidenceLinks(item.evidence)}
      </article>)}
    </section>}

    {analysis.reasoning_observations.length > 0 && <section className="semantic-preview-section">
      <h4>Observable reasoning <span>{analysis.reasoning_observations.length}</span></h4>
      {analysis.reasoning_observations.map((item, index) => <article className="semantic-observation" key={index}>
        <div className="semantic-observation-meta"><span>{item.behaviour.replaceAll('_', ' ')}</span><span>{item.actor_role}</span><span>{item.outcome_assessment.replaceAll('_', ' ')}</span></div>
        <p>{item.observation}</p>
        {evidenceLinks(item.evidence)}
      </article>)}
    </section>}

    {analysis.decisions.length > 0 && <section className="semantic-preview-section">
      <h4>Decisions <span>{analysis.decisions.length}</span></h4>
      {analysis.decisions.map((item, index) => <article className="semantic-observation" key={index}>
        <p>{item.decision_text}</p>
        <div className="semantic-observation-meta"><span>{item.decision_maker_role}</span><span>{item.state.replaceAll('_', ' ')}</span></div>
        {item.rationale && <small>Rationale: {item.rationale}</small>}
        {item.alternatives.length > 0 && <small>Alternatives: {item.alternatives.join(' · ')}</small>}
        {evidenceLinks(item.evidence)}
      </article>)}
    </section>}

    {analysis.knowledge_items.length > 0 && <section className="semantic-preview-section">
      <h4>Knowledge candidates <span>{analysis.knowledge_items.length}</span></h4>
      {analysis.knowledge_items.map((item, index) => <article className="semantic-observation" key={index}>
        <div className="semantic-observation-meta"><span>{item.kind.replaceAll('_', ' ')}</span><span>{item.scope}</span><span>{item.interpretation_class}</span></div>
        <b>{item.canonical_text}</b>
        {item.description && <p>{item.description}</p>}
        {item.exact_span && <blockquote>{item.exact_span}</blockquote>}
        {sourceLinks(item.source_message_ids)}
      </article>)}
    </section>}

    {analysis.open_questions.length > 0 && <section className="semantic-preview-section">
      <h4>Open questions <span>{analysis.open_questions.length}</span></h4>
      {analysis.open_questions.map((item, index) => <article className="semantic-observation" key={index}>
        <p>{item.question_text}</p>
        <small>{item.interpretation_class} interpretation</small>
        {sourceLinks(item.source_message_ids)}
      </article>)}
    </section>}

    {analysis.limitations.length > 0 && <section className="semantic-preview-limitations">
      <b>Analysis limitations</b>
      <ul>{analysis.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul>
    </section>}
    {result.redaction_report.redactions_count > 0 && <p className="semantic-redaction-note">Redacted {result.redaction_report.redactions_count} detected credential-like value(s) before local analysis.</p>}
    <p className="semantic-preview-footnote">{result.persisted ? `Saved in semantic run ${(result.semantic_run_id || '').slice(0, 12)}. Knowledge and observations remain candidates until reviewed. ` : 'This is an unpersisted preview. ' }Source links identify the messages used as evidence; they do not independently establish factual truth.</p>
  </section>;
}

function Stat({ icon: Icon, label, value }: { icon: typeof Activity; label: string; value: string | number }) {
  return <div className="stat-card"><div className="stat-icon"><Icon size={18}/></div><span>{label}</span><strong>{value}</strong></div>;
}
function Check({ checked, onChange, title, desc }: { checked: boolean; onChange: (v: boolean) => void; title: string; desc: string }) {
  return <label className="permission-row"><input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)}/><span><b>{title}</b><small>{desc}</small></span></label>;
}
function ConversationList({ conversations, onSelect, selected }: { conversations: Conversation[]; onSelect: (id: string) => void; selected?: string | null }) {
  if (!conversations.length) return <div className="empty-state"><Archive size={28}/><h3>No conversations imported</h3><p>Import an official archive or paste a transcript to begin.</p></div>;
  return <div className="conversation-list">{conversations.map((item) => <button key={item.id} className={`conversation-row ${selected === item.id ? 'selected' : ''}`} onClick={() => onSelect(item.id)}><span className="conversation-icon"><MessageSquare size={17}/></span><span className="conversation-main"><b>{item.title}</b><small>{item.provider} · {item.message_count} messages</small></span><span className="conversation-date">{new Date(item.imported_at).toLocaleDateString()}</span><ChevronRight size={15}/></button>)}</div>;
}