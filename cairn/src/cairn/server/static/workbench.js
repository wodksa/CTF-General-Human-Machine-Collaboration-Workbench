/* Cairn CTF v3 Single-Screen Zero-Scroll Cockpit Mixin
 * - Left Competition Rail (in-place switching + New Competition)
 * - Single-Viewport Zero-Page-Scroll Cockpit:
 *     1) Top Slim Command Strip (KPIs + Export WP+JSONL + New Challenge)
 *     2) Upper Local-Scroll Flag Spotlight Strip (+ View All Modal)
 *     3) Lower Local-Scroll Challenge Status Matrix (click into classic Node-by-Node Graph)
 * - Automatic Decision-Layer Auto-Tuning (no manual fast/heavy tiers)
 * - 1-click raw .jsonl AI Session Log + WriteUp export
 * - Unified 4-Tab Settings Center & Co-op Drawer (Shared Browser + xterm.js PTY Terminal)
 */
window.workbenchMixin = function workbenchMixin() {
  return {
    // ── Aggregated Warroom / Cockpit State ──
    warroom: {
      active_competition_id: 'default_ctf',
      competitions: [],
      comp_stats: {},
      limits: { max_running_projects: 4, max_project_workers: 2, max_workers: 8 },
      hardware: { cpus: 2, load_1m: 0, ram_total_gb: 8, ram_avail_gb: 4, ram_used_gb: 4, ram_used_pct: 50, running_cairn_containers: 0 },
      assessment: { est_ram_gb: 3.0, ram_ratio_pct: 45, level: 'safe', message: '', recommended_projects: 4, recommended_workers: 8 },
      browser: { service_status: 'inactive', running: false, novnc_port: 6080, cdp_url: 'http://127.0.0.1:9222', browser: '', tabs: [] },
      flag_alerts: [],
      human_requests: [],
      projects: [],
      live_feed: [],
      stats: { total: 0, active: 0, pending_confirm: 0, solved: 0, working_slots: 0 },
    },
    activeCompId: 'default_ctf',
    cockpitTrackFilter: 'all',
    _seenFlagKeys: {},
    flagBusyId: '',
    autoTuningProject: false,
    showAdvancedCreate: false,

    // ── Modals ──
    showAllFlagsModal: false,
    showNewCompModal: false,
    newCompForm: {
      name: '',
      flag_regex: '(?:CISCN|ciscn|flag|FLAG|ctf|CTF|DASCTF|QWB)\\{[^}\\r\\n]{3,160}\\}',
      wp_template: '',
    },
    showSettingsCenter: false,
    settingsTab: 'perf', // 'perf' | 'ai' | 'comp' | 'sys'

    // ── Concurrency Sliders ──
    limitsDraft: { max_running_projects: 4, max_project_workers: 2, max_workers: 8 },
    savingLimits: false,

    // ── Competition & Optional Platform Form ──
    compForm: {
      id: '',
      name: '',
      flag_regex: '(?:CISCN|ciscn|flag|FLAG|ctf|CTF|DASCTF|QWB)\\{[^}\\r\\n]{3,160}\\}',
      compliance_mode: 'manual',
      platform_type: 'none',
      platform_config: { url: '', token: '', cookie: '', game_id: '' },
      wp_template: '',
    },
    savingComp: false,
    syncingPlatform: false,
    sniffingPlatform: false,
    sniffResult: null,
    syncAutoStart: false,

    // ── Reject Flag Note Modal ──
    showRejectFlagModal: false,
    rejectFlagForm: { project_id: '', title: '', flag: '', note: '' },

    // ── WriteUp Preview Modal ──
    showWpModal: false,
    wpModalTitle: '',
    wpModalProjectId: '',
    wpModalMarkdown: '',
    wpModalStatus: 'none',

    // ── Co-op Slide-Over Drawer (Shared Browser + xterm.js PTY Terminal) ──
    coopDrawerOpen: false,
    coopTab: 'browser', // 'browser' | 'terminal'
    browserUrlInput: '',
    browserBusy: false,
    browserIframeKey: 1,
    terminalTarget: 'host',
    terminalStatus: 'disconnected',
    _xterm: null,
    _xtermFit: null,
    _termWs: null,
    _termResizeObs: null,

    trackOptions: [
      { value: 'auto', label: '自动识别' },
      { value: 'web', label: 'Web' },
      { value: 'pwn', label: 'Pwn' },
      { value: 'crypto', label: 'Crypto' },
      { value: 'reverse', label: 'Reverse' },
      { value: 'misc', label: 'Misc' },
      { value: 'ai', label: 'AI' },
    ],

    trackBadgeClass(track) {
      const m = {
        web: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
        pwn: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
        crypto: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
        reverse: 'bg-violet-500/15 text-violet-300 border-violet-500/30',
        misc: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
        ai: 'bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30',
        auto: 'bg-slate-700/60 text-slate-300 border-slate-600/50',
      };
      return m[(track || 'auto').toLowerCase()] || m.auto;
    },

    formatElapsed(sec) {
      const s = Math.max(0, Number(sec) || 0);
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const r = s % 60;
      if (h > 0) return `${h}h${String(m).padStart(2, '0')}m`;
      return `${String(m).padStart(2, '0')}m${String(r).padStart(2, '0')}s`;
    },

    activeCompetitionObj() {
      const comps = this.warroom.competitions || [];
      return comps.find(c => c.id === this.activeCompId) || comps[0] || { id: 'default_ctf', name: '通用 CTF 实战', flag_regex: '' };
    },

    compProgressFor(compId) {
      const st = (this.warroom.comp_stats || {})[compId] || { total: 0, active: 0, solved: 0, pending: 0 };
      const pct = st.total > 0 ? Math.round((st.solved / st.total) * 100) : 0;
      return { ...st, pct };
    },

    cockpitAllCompProjects() {
      const cid = this.activeCompId || 'default_ctf';
      return (this.warroom.projects || []).filter(p => (p.meta?.competition_id || 'default_ctf') === cid);
    },

    cockpitTrackCount(trackVal) {
      const all = this.cockpitAllCompProjects();
      if (trackVal === 'all') return all.length;
      return all.filter(p => (p.meta?.track || 'auto').toLowerCase() === trackVal).length;
    },

    cockpitProjects() {
      const list = this.cockpitAllCompProjects().filter(p => {
        if (this.cockpitTrackFilter === 'all') return true;
        return (p.meta?.track || 'auto').toLowerCase() === this.cockpitTrackFilter;
      });
      const rank = (p) => {
        const fs = p.meta?.flag_status || 'none';
        if (fs === 'pending_confirm' || fs === 'submit_failed') return 0;
        if (p.need_human) return 1;
        if (p.status === 'active') return 2;
        if (p.status === 'stopped') return 3;
        return 4;
      };
      return [...list].sort((a, b) => rank(a) - rank(b));
    },

    cockpitFlags() {
      const cid = this.activeCompId || 'default_ctf';
      return (this.warroom.flag_alerts || []).filter(a => (a.competition_id || 'default_ctf') === cid);
    },

    cockpitStats() {
      const all = this.cockpitAllCompProjects();
      const flags = this.cockpitFlags();
      return {
        total: all.length,
        active: all.filter(p => p.status === 'active').length,
        pending: flags.filter(a => a.flag_status === 'pending_confirm' || a.flag_status === 'submit_failed').length,
        solved: all.filter(p => p.status === 'completed' || p.meta?.flag_status === 'confirmed_correct').length,
      };
    },

    projectTileClass(card) {
      const fs = card.meta?.flag_status || 'none';
      if (fs === 'pending_confirm' || fs === 'submit_failed') {
        return 'border-emerald-400/70 bg-emerald-500/[0.09] hover:border-emerald-300';
      }
      if (card.need_human) {
        return 'border-amber-400/75 bg-amber-500/[0.10] hover:border-amber-300';
      }
      if (card.status === 'active') {
        return 'border-sky-500/55 bg-sky-500/[0.07] hover:border-sky-400';
      }
      if (card.status === 'completed' || fs === 'confirmed_correct') {
        return 'border-indigo-500/40 bg-slate-900/80 hover:border-indigo-400';
      }
      return 'border-slate-800 bg-slate-950/70 opacity-80 hover:border-slate-600';
    },

    projectTileSubtitle(card) {
      const fs = card.meta?.flag_status || 'none';
      if (fs === 'pending_confirm' || fs === 'submit_failed') return '🚩 已出 Flag · 待交';
      if (card.need_human) return '🙋 需人工协助（已暂停）';
      if (card.status === 'completed' || fs === 'confirmed_correct') {
        return card.meta?.wp_status === 'generating' ? '✅ 已AK · 撰写WP中...' : '✅ 已AK · 可下载WP/.jsonl';
      }
      if (card.status === 'active') {
        const w = card.working_intent_count || 0;
        const phase = card.reason_worker ? '决策推理中' : (w > 0 ? `AI 执行中 (${w}路)` : 'AI 运行中');
        const th = card.meta?.auto_thinking ? ` · ${card.meta.auto_thinking}` : '';
        return phase + th;
      }
      return '⏸ 已暂停';
    },

    async selectCompetition(compId) {
      if (!compId) return;
      this.activeCompId = compId;
      this.cockpitTrackFilter = 'all';
      try { localStorage.setItem('cairn.activeCompId', compId); } catch {}
      try { await this.api('PUT', `/ciscn/competitions/${encodeURIComponent(compId)}/activate`); } catch {}
      if (this.view === 'graph') {
        this.backToList();
      }
      await this.loadWarroom(true);
    },

    openNewCompetitionModal() {
      const active = this.activeCompetitionObj();
      this.newCompForm = {
        name: '',
        flag_regex: active?.flag_regex || '(?:CISCN|ciscn|flag|FLAG|ctf|CTF|DASCTF|QWB)\\{[^}\\r\\n]{3,160}\\}',
        wp_template: active?.wp_template || '',
      };
      this.showNewCompModal = true;
    },

    async createNewCompetition() {
      const name = (this.newCompForm.name || '').trim();
      if (!name || this.savingComp) return;
      this.savingComp = true;
      try {
        const res = await this.api('POST', '/ciscn/competitions', {
          name,
          flag_regex: this.newCompForm.flag_regex,
          compliance_mode: 'manual',
          platform_type: 'none',
          platform_config: {},
          wp_template: this.newCompForm.wp_template,
        });
        this.showNewCompModal = false;
        this.activeCompId = res.id;
        try { localStorage.setItem('cairn.activeCompId', res.id); } catch {}
        await this.loadWarroom(true);
        if (this.view === 'graph') this.backToList();
        this.showToast(`已创建并进入赛事「${res.name}」`);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.savingComp = false;
      }
    },

    async loadWarroom(silent = false) {
      try {
        const data = await this.api('GET', '/ciscn/warroom');
        if (!data) return;
        this.warroom = data;
        if (data.dispatcher) this.dispatcher = data.dispatcher;

        // Keep activeCompId synced cleanly
        const comps = data.competitions || [];
        let saved = '';
        try { saved = localStorage.getItem('cairn.activeCompId') || ''; } catch {}
        const preferred = this.activeCompId || saved || data.active_competition_id || 'default_ctf';
        if (comps.some(c => c.id === preferred)) {
          this.activeCompId = preferred;
        } else if (comps.length > 0) {
          this.activeCompId = comps[0].id;
        }

        if (!this.showSettingsCenter && data.limits) {
          this.limitsDraft = { ...data.limits };
        }

        // Play chime once for newly arrived candidate Flags
        const actionable = (data.flag_alerts || []).filter(a => a.flag_status === 'pending_confirm' || a.flag_status === 'submit_failed');
        for (const a of actionable) {
          const key = `${a.project_id}:${a.flag}:${a.flag_status}`;
          if (!this._seenFlagKeys[key]) {
            this._seenFlagKeys[key] = true;
            if (Object.keys(this._seenFlagKeys).length > 1) {
              this.playFlagChime();
            }
          }
        }
        if (actionable.length > 0) {
          document.title = `🚩 [${actionable.length}个Flag待交] Cairn CTF`;
        } else if ((this.humanRequests || []).length > 0) {
          document.title = `🙋 [AI求助(${this.humanRequests.length})] Cairn CTF`;
        } else {
          document.title = `${this.activeCompetitionObj()?.name || 'Cairn CTF'} · 一屏总控台`;
        }
      } catch (e) {
        if (!silent) console.error('loadWarroom failed:', e);
      }
    },

    playFlagChime() {
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        [523.25, 659.25, 783.99, 1046.5].forEach((freq, i) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = 'triangle';
          osc.frequency.value = freq;
          gain.gain.value = 0.08;
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(ctx.currentTime + i * 0.09);
          osc.stop(ctx.currentTime + i * 0.09 + 0.14);
        });
      } catch {}
    },

    // ── Reliable non-popup-blocked file download helper ──
    triggerFileDownload(url) {
      const a = document.createElement('a');
      a.href = url;
      a.download = '';
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => a.remove(), 1000);
    },

    // ── Unified 4-Tab Settings Center ──
    async openSettingsCenter(tab = 'perf') {
      this.settingsTab = tab;
      this.providerFetchStatus = null;
      this.showSettingsCenter = true;
      const comp0 = this.activeCompetitionObj();
      if (comp0 && comp0.id) this.editCompetition(comp0);
      await Promise.all([
        this.loadRuntimeLimits(),
        this.loadAiProviders(),
        this.loadSettings(),
        (this.warroom.competitions || []).length ? Promise.resolve() : this.loadWarroom(true),
      ]);
      const comp = this.activeCompetitionObj();
      if (comp && comp.id) this.editCompetition(comp);
    },

    async loadRuntimeLimits() {
      try {
        const res = await this.api('GET', '/ciscn/runtime/limits');
        if (res) {
          this.warroom.limits = res.limits;
          this.warroom.hardware = res.hardware;
          this.warroom.assessment = res.assessment;
          this.limitsDraft = { ...res.limits };
        }
      } catch {}
    },

    liveDraftAssessment() {
      const hw = this.warroom.hardware || { cpus: 2, ram_total_gb: 8, ram_avail_gb: 4 };
      const mrp = Number(this.limitsDraft.max_running_projects) || 1;
      const mw = Number(this.limitsDraft.max_workers) || 1;
      const total = Number(hw.ram_total_gb) || 8;
      const cpus = Math.max(1, Number(hw.cpus) || 2);
      const est = Number((1.1 + mrp * 0.35 + mw * 0.12).toFixed(2));
      const ratio = total > 0 ? (est / total) * 100 : 0;
      const cpuRatio = mw / (cpus * 4.0);
      const recProj = Math.max(2, Math.min(30, Math.floor(Math.max(1.0, total - 1.3) / 0.59)));
      const recWorkers = Math.max(2, Math.min(64, Math.min(recProj * 2, cpus * 5)));
      let level = 'safe';
      let label = `负载健康 · 预计峰值 ${est}GB / ${total}GB（${cpus}核，推荐 ≤${recProj} 题 / ${recWorkers} 路）`;
      if (ratio >= 95 || est > total) {
        level = 'overload';
        label = `过载风险 · 预计 ${est}GB 超出宿主机 ${total}GB（建议 ≤${recProj} 题 / ${recWorkers} 路）`;
      } else if (ratio >= 72 || cpuRatio > 1.25) {
        level = 'warn';
        label = `高负载提示 · 预计 ${est}GB / ${total}GB（请留意内存余量）`;
      }
      return { est, ratio: Math.min(100, Math.round(ratio)), level, label, recProj, recWorkers };
    },

    applyRecommendedLimits() {
      const est = this.liveDraftAssessment();
      this.limitsDraft.max_running_projects = est.recProj;
      this.limitsDraft.max_project_workers = Math.min(3, Math.max(1, Math.floor(est.recWorkers / Math.max(1, est.recProj))));
      this.limitsDraft.max_workers = est.recWorkers;
    },

    async saveRuntimeLimits() {
      if (this.savingLimits) return;
      this.savingLimits = true;
      try {
        const payload = {
          max_running_projects: Number(this.limitsDraft.max_running_projects),
          max_project_workers: Math.min(Number(this.limitsDraft.max_project_workers), Number(this.limitsDraft.max_workers)),
          max_workers: Number(this.limitsDraft.max_workers),
        };
        const res = await this.api('PUT', '/ciscn/runtime/limits', payload);
        this.warroom.limits = res.limits;
        this.warroom.hardware = res.hardware;
        this.warroom.assessment = res.assessment;
        this.showToast(`并发配额已热生效：${res.limits.max_running_projects} 题并行 / 单题 ${res.limits.max_project_workers} / 全局 ${res.limits.max_workers}`);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.savingLimits = false;
      }
    },

    // ── Competition Edit & Platform Optional Sync ──
    editCompetition(comp) {
      const pc = comp.platform_config || {};
      this.compForm = {
        id: comp.id,
        name: comp.name || '',
        flag_regex: comp.flag_regex || '',
        compliance_mode: comp.compliance_mode || 'manual',
        platform_type: comp.platform_type || 'none',
        platform_config: {
          url: pc.url || '',
          token: '',
          cookie: '',
          token_masked: pc.token_masked || '',
          cookie_masked: pc.cookie_masked || '',
          game_id: pc.game_id || '',
          discovered: pc.discovered || null,
        },
        wp_template: comp.wp_template || '',
      };
    },

    async saveCompetition() {
      if (this.savingComp) return;
      this.savingComp = true;
      try {
        const res = await this.api('POST', '/ciscn/competitions', this.compForm);
        await this.loadWarroom(true);
        this.editCompetition(res);
        this.showToast(`赛事「${res.name}」配置已保存`);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.savingComp = false;
      }
    },

    async deleteCompetitionById(compId) {
      if (!compId || compId === 'default_ctf') return;
      if (!confirm('确认删除该赛事？（原题目仍会保留）')) return;
      try {
        await this.api('DELETE', `/ciscn/competitions/${encodeURIComponent(compId)}`);
        this.activeCompId = 'default_ctf';
        await this.loadWarroom(true);
        this.editCompetition(this.activeCompetitionObj());
        this.showToast('赛事已删除');
      } catch (e) {
        this.showToast(e.message, 'error');
      }
    },

    async runPlatformSniff() {
      const cid = this.compForm.id || this.activeCompId || 'default_ctf';
      if (this.sniffingPlatform) return;
      this.sniffingPlatform = true;
      try {
        if (this.compForm.name) await this.api('POST', '/ciscn/competitions', this.compForm);
        const res = await this.api('POST', `/ciscn/competitions/${encodeURIComponent(cid)}/platform/sniff`, {
          target_url: this.compForm.platform_config?.url || '',
          wait_seconds: 3.5,
        });
        this.sniffResult = res;
        this.showToast(`嗅探完成！捕获 ${res.captured_count} 条接口请求`);
        await this.loadWarroom(true);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.sniffingPlatform = false;
      }
    },

    async runPlatformSync() {
      const cid = this.compForm.id || this.activeCompId || 'default_ctf';
      if (this.syncingPlatform) return;
      this.syncingPlatform = true;
      try {
        if (this.compForm.name) await this.api('POST', '/ciscn/competitions', this.compForm);
        const res = await this.api(
          'POST',
          `/ciscn/competitions/${encodeURIComponent(cid)}/platform/sync?auto_start=${this.syncAutoStart ? 'true' : 'false'}`
        );
        this.showToast(`拉取完成：新建 ${res.created_count} 题，跳过已有 ${res.skipped_existing} 题`);
        await this.loadProjects();
        await this.loadWarroom(true);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.syncingPlatform = false;
      }
    },

    exportCompetitionAll(compId) {
      const cid = compId || this.activeCompId || 'default_ctf';
      this.showToast('正在打包本场所有 WriteUp 与 AI 原始会话 (.jsonl)...');
      this.triggerFileDownload(`/ciscn/competitions/${encodeURIComponent(cid)}/export-all`);
    },

    // ── Raw AI Session .jsonl Download ──
    async downloadSessionJsonl(projectId) {
      if (!projectId) return;
      try {
        const info = await this.api('GET', `/ciscn/projects/${encodeURIComponent(projectId)}/session-jsonl?check=true`);
        if (!info?.available) {
          this.showToast('该题尚未产生 AI 会话日志（.jsonl），请等待 AI 运行后再下载', 'error');
          return;
        }
        this.triggerFileDownload(`/ciscn/projects/${encodeURIComponent(projectId)}/session-jsonl`);
        this.showToast(`开始下载原始 AI 会话文件（${info.session_files} 段会话，${this.formatBytes(info.bytes)}）`);
      } catch (e) {
        this.showToast(e.message, 'error');
      }
    },

    // ── Flag Confirm / Reject / WriteUp ──
    async copyFlagValue(flag) {
      if (!flag) return;
      try {
        await this.copyText(flag);
        this.showToast(`已复制 Flag：${flag}`);
      } catch {
        this.showToast('复制失败，请手动选中复制', 'error');
      }
    },

    async confirmFlagAction(projectId, flag) {
      if (!projectId || this.flagBusyId) return;
      this.flagBusyId = projectId;
      try {
        await this.api('POST', `/ciscn/projects/${encodeURIComponent(projectId)}/flag/confirm`, {
          flag: flag || '',
          generate_wp: true,
        });
        this.showToast('✅ 已确认 Flag 正确（AK），决策大脑正在后台按模板撰写 WriteUp！');
        await this.loadWarroom(true);
        await this.loadProjects();
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.flagBusyId = '';
      }
    },

    openRejectFlagModal(alertItem) {
      this.rejectFlagForm = {
        project_id: alertItem.project_id,
        title: alertItem.title,
        flag: alertItem.flag || '',
        note: '',
      };
      this.showRejectFlagModal = true;
    },

    async submitRejectFlag() {
      const pid = this.rejectFlagForm.project_id;
      if (!pid || this.flagBusyId) return;
      this.flagBusyId = pid;
      try {
        await this.api('POST', `/ciscn/projects/${encodeURIComponent(pid)}/flag/reject`, {
          flag: this.rejectFlagForm.flag,
          note: this.rejectFlagForm.note,
        });
        this.showRejectFlagModal = false;
        this.showToast('❌ 已反馈错误 Flag，AI 已立即恢复继续解题！');
        await this.loadWarroom(true);
        await this.loadProjects();
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.flagBusyId = '';
      }
    },

    async openWpModalForProject(projectId, title) {
      this.wpModalProjectId = projectId;
      this.wpModalTitle = title || projectId;
      this.wpModalMarkdown = '加载中...';
      this.wpModalStatus = 'loading';
      this.showWpModal = true;
      try {
        const ai = await this.api('GET', `/ciscn/projects/${encodeURIComponent(projectId)}/wp/ai`);
        this.wpModalStatus = ai?.wp_status || 'none';
        if (ai?.exists && ai?.markdown) {
          this.wpModalMarkdown = ai.markdown;
        } else {
          this.wpModalMarkdown = await this.fetchText(`/ciscn/projects/${encodeURIComponent(projectId)}/wp`);
        }
      } catch (e) {
        this.wpModalMarkdown = `加载 WriteUp 失败：${e.message}`;
      }
    },

    async regenerateAiWp(projectId) {
      if (!projectId) return;
      this.wpModalStatus = 'generating';
      this.showToast('决策大脑正在按赛事模板撰写 WriteUp...');
      try {
        const res = await this.api('POST', `/ciscn/projects/${encodeURIComponent(projectId)}/wp/generate?sync=true`);
        this.wpModalStatus = res?.wp_status || 'ready';
        if (res?.markdown) this.wpModalMarkdown = res.markdown;
        this.showToast('AI 模板 WriteUp 已生成完成！');
        await this.loadWarroom(true);
      } catch (e) {
        this.wpModalStatus = 'failed';
        this.showToast(e.message, 'error');
      }
    },

    // ── Embedded Co-op Slide-Over Drawer (Shared Browser + xterm.js PTY Terminal) ──
    openCoopDrawer(tab = 'browser', targetProjectId = null) {
      this.coopTab = tab;
      this.coopDrawerOpen = true;
      if (tab === 'browser') {
        this.loadBrowserStatus();
      } else if (tab === 'terminal') {
        if (targetProjectId) {
          this.terminalTarget = targetProjectId;
        } else if (this.selectedProjectId && this.view === 'graph') {
          this.terminalTarget = this.selectedProjectId;
        }
        this.$nextTick(() => this.connectWebTerminal());
      }
    },

    closeCoopDrawer() {
      this.coopDrawerOpen = false;
    },

    sharedBrowserIframeUrl() {
      const host = window.location.hostname || '127.0.0.1';
      const port = this.warroom.browser?.novnc_port || 6080;
      return `http://${host}:${port}/vnc.html?autoconnect=1&resize=scale&reconnect=1&reconnect_delay=1500&v=${this.browserIframeKey}`;
    },

    async loadBrowserStatus() {
      try {
        const res = await this.api('GET', '/ciscn/browser/status');
        if (res) this.warroom.browser = res;
      } catch {}
    },

    async controlSharedBrowser(action) {
      if (this.browserBusy) return;
      this.browserBusy = true;
      try {
        const res = await this.api('POST', `/ciscn/browser/control?action=${encodeURIComponent(action)}`);
        this.warroom.browser = res;
        if (action !== 'stop') this.browserIframeKey += 1;
        this.showToast(action === 'stop' ? '共享浏览器已停止' : '共享浏览器已就绪');
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.browserBusy = false;
      }
    },

    async navigateSharedBrowser() {
      const url = (this.browserUrlInput || '').trim();
      if (!url) return;
      try {
        await this.api('POST', '/ciscn/browser/navigate', { url });
        this.showToast(`已跳转：${url}`);
        setTimeout(() => this.loadBrowserStatus(), 800);
      } catch (e) {
        this.showToast(e.message, 'error');
      }
    },

    disconnectWebTerminal() {
      if (this._termWs) {
        try { this._termWs.close(); } catch {}
        this._termWs = null;
      }
      this.terminalStatus = 'disconnected';
    },

    connectWebTerminal(targetOverride = null) {
      if (targetOverride) this.terminalTarget = targetOverride;
      const target = this.terminalTarget || 'host';
      const mount = document.getElementById('coop-xterm-container');
      if (!mount) return;
      if (typeof window.Terminal === 'undefined') {
        mount.innerHTML = '<div class="p-4 text-xs text-rose-400 font-mono">xterm.js 未加载，请刷新页面重试</div>';
        return;
      }

      this.disconnectWebTerminal();
      if (!this._xterm) {
        const term = new window.Terminal({
          cursorBlink: true,
          fontSize: 13,
          fontFamily: 'JetBrains Mono, Menlo, Monaco, Consolas, monospace',
          theme: {
            background: '#070b14',
            foreground: '#e2e8f0',
            cursor: '#38bdf8',
            selectionBackground: 'rgba(56, 189, 248, 0.3)',
          },
          scrollback: 5000,
        });
        const fitAddon = window.FitAddon ? new window.FitAddon.FitAddon() : null;
        if (fitAddon) term.loadAddon(fitAddon);
        mount.innerHTML = '';
        term.open(mount);
        if (fitAddon) {
          setTimeout(() => { try { fitAddon.fit(); } catch {} }, 80);
        }
        term.onData((data) => {
          if (this._termWs && this._termWs.readyState === WebSocket.OPEN) this._termWs.send(data);
        });
        term.onResize(({ cols, rows }) => {
          if (this._termWs && this._termWs.readyState === WebSocket.OPEN) {
            this._termWs.send(JSON.stringify({ type: 'resize', cols, rows }));
          }
        });
        this._xterm = term;
        this._xtermFit = fitAddon;
        if (typeof ResizeObserver !== 'undefined') {
          this._termResizeObs = new ResizeObserver(() => { try { this._xtermFit?.fit(); } catch {} });
          this._termResizeObs.observe(mount);
        }
      } else {
        this._xterm.reset();
        try { this._xtermFit?.fit(); } catch {}
      }

      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${proto}//${window.location.host}/ciscn/ws/terminal/${encodeURIComponent(target)}`;
      this.terminalStatus = 'connecting';
      this._xterm.writeln(`\x1b[36m[Cairn 独立容器终端] Connecting to ${target === 'host' ? 'Kali 宿主机' : '独立容器 ' + target}...\x1b[0m`);

      const ws = new WebSocket(wsUrl);
      this._termWs = ws;
      ws.onopen = () => {
        this.terminalStatus = 'connected';
        try {
          this._xtermFit?.fit();
          ws.send(JSON.stringify({ type: 'resize', cols: this._xterm.cols || 100, rows: this._xterm.rows || 28 }));
        } catch {}
        this._xterm.focus();
      };
      ws.onmessage = (ev) => { if (typeof ev.data === 'string') this._xterm.write(ev.data); };
      ws.onerror = () => { this._xterm.writeln('\r\n\x1b[31m[WebSocket error]\x1b[0m'); };
      ws.onclose = () => {
        this.terminalStatus = 'disconnected';
        this._xterm.writeln('\r\n\x1b[33m[会话已关闭 — 点击「重连」恢复]\x1b[0m');
      };
    },
  };
};
