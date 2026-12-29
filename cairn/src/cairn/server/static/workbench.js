/* Cairn Next-Gen CTF Workbench Mixin
 * - War Room Big-Screen Command Center + Flag Confirm/Reject Loop + AI Template WP
 * - Dynamic Concurrency Sliders + Host Hardware Capacity Gauge
 * - Multi-Competition & Full-Track Management + Platform Automation (CTFd / GZCTF / CDP Browser)
 * - Embedded Sidebar Co-op Drawer (Shared noVNC+CDP Browser & xterm.js WebSocket PTY Terminal)
 */
window.workbenchMixin = function workbenchMixin() {
  return {
    // ── War Room & Competitions ──
    warroom: {
      active_competition_id: 'default_ctf',
      competitions: [],
      limits: { max_running_projects: 4, max_project_workers: 2, max_workers: 8 },
      hardware: { cpus: 2, load_1m: 0, ram_total_gb: 8, ram_avail_gb: 4, ram_used_gb: 4, ram_used_pct: 50, running_cairn_containers: 0 },
      assessment: { est_ram_gb: 3.5, ram_ratio_pct: 45, level: 'safe', message: '', recommended_projects: 4, recommended_workers: 8 },
      browser: { service_status: 'inactive', running: false, novnc_port: 6080, cdp_url: 'http://127.0.0.1:9222', browser: '', tabs: [] },
      flag_alerts: [],
      human_requests: [],
      projects: [],
      live_feed: [],
      stats: { total: 0, active: 0, pending_confirm: 0, solved: 0, working_slots: 0 },
    },
    warroomFilterComp: 'all',
    warroomFilterTrack: 'all',
    warroomLoading: false,
    _seenFlagKeys: {},
    flagBusyId: '',

    // ── Concurrency Sliders Modal ──
    showConcurrencyModal: false,
    limitsDraft: { max_running_projects: 4, max_project_workers: 2, max_workers: 8 },
    savingLimits: false,

    // ── Competition & Platform Automation Modal ──
    showCompModal: false,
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

    // ── AI WP Preview Modal (from War Room) ──
    showWpModal: false,
    wpModalTitle: '',
    wpModalProjectId: '',
    wpModalMarkdown: '',
    wpModalStatus: 'none',

    // ── Co-op Slide-Over Drawer (Shared Browser + xterm.js PTY Terminal) ──
    coopDrawerOpen: false,
    coopTab: 'browser', // 'browser' | 'terminal'
    coopWidth: 680,
    browserUrlInput: '',
    browserBusy: false,
    browserIframeKey: 1,
    terminalTarget: 'host',
    terminalStatus: 'disconnected', // 'disconnected' | 'connecting' | 'connected'
    _xterm: null,
    _xtermFit: null,
    _termWs: null,
    _termResizeObs: null,

    // ── Track & Priority helpers ──
    trackOptions: [
      { value: 'auto', label: '自动识别 (Auto)' },
      { value: 'web', label: 'Web' },
      { value: 'pwn', label: 'Pwn' },
      { value: 'crypto', label: 'Crypto' },
      { value: 'reverse', label: 'Reverse' },
      { value: 'misc', label: 'Misc' },
      { value: 'ai', label: 'AI 安全' },
    ],

    trackBadgeClass(track) {
      const m = {
        web: 'bg-sky-500/20 text-sky-300 border-sky-500/30',
        pwn: 'bg-rose-500/20 text-rose-300 border-rose-500/30',
        crypto: 'bg-amber-500/20 text-amber-300 border-amber-500/30',
        reverse: 'bg-violet-500/20 text-violet-300 border-violet-500/30',
        misc: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30',
        ai: 'bg-fuchsia-500/20 text-fuchsia-300 border-fuchsia-500/30',
        auto: 'bg-slate-500/20 text-slate-300 border-slate-500/30',
      };
      return m[(track || 'auto').toLowerCase()] || m.auto;
    },

    trackLightBadgeClass(track) {
      const m = {
        web: 'bg-sky-50 text-sky-700 border-sky-200',
        pwn: 'bg-rose-50 text-rose-700 border-rose-200',
        crypto: 'bg-amber-50 text-amber-700 border-amber-200',
        reverse: 'bg-violet-50 text-violet-700 border-violet-200',
        misc: 'bg-emerald-50 text-emerald-700 border-emerald-200',
        ai: 'bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200',
        auto: 'bg-slate-100 text-slate-600 border-slate-200',
      };
      return m[(track || 'auto').toLowerCase()] || m.auto;
    },

    complianceLabel(mode) {
      return {
        manual: '纯手动安全模式',
        semi_auto: '半自动（同步+开靶机）',
        full_auto: '全自动（含交Flag）',
      }[mode] || '纯手动安全模式';
    },

    formatElapsed(sec) {
      const s = Math.max(0, Number(sec) || 0);
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const r = s % 60;
      if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
      return `${m}m ${String(r).padStart(2, '0')}s`;
    },

    projectMetaFor(pid) {
      const card = (this.warroom.projects || []).find(p => p.id === pid);
      return card?.meta || { competition_id: 'default_ctf', track: 'auto', priority: 'normal', flag_status: 'none' };
    },

    activeCompetitionObj() {
      const comps = this.warroom.competitions || [];
      return comps.find(c => c.id === this.warroom.active_competition_id) || comps[0] || null;
    },

    filteredWarroomProjects() {
      return (this.warroom.projects || []).filter(p => {
        if (this.warroomFilterComp && this.warroomFilterComp !== 'all') {
          if ((p.meta?.competition_id || 'default_ctf') !== this.warroomFilterComp) return false;
        }
        if (this.warroomFilterTrack && this.warroomFilterTrack !== 'all') {
          if ((p.meta?.track || 'auto') !== this.warroomFilterTrack) return false;
        }
        return true;
      });
    },

    filteredListProjects() {
      if (!this.warroomFilterComp || this.warroomFilterComp === 'all') return this.projects;
      const byId = new Map((this.warroom.projects || []).map(p => [p.id, p.meta]));
      return this.projects.filter(p => {
        const m = byId.get(p.id);
        return !m || (m.competition_id || 'default_ctf') === this.warroomFilterComp;
      });
    },

    switchView(targetView) {
      if (targetView === 'warroom') {
        this.view = 'warroom';
        if (location.hash !== '#/warroom') location.hash = '#/warroom';
        this.loadWarroom(true);
      } else if (targetView === 'list') {
        this.backToList();
      }
    },

    async loadWarroom(silent = false) {
      if (!silent) this.warroomLoading = true;
      try {
        const data = await this.api('GET', '/ciscn/warroom');
        if (!data) return;
        this.warroom = data;
        if (data.dispatcher) this.dispatcher = data.dispatcher;
        // Sync draft limits if modal is closed
        if (!this.showConcurrencyModal && data.limits) {
          this.limitsDraft = { ...data.limits };
        }
        // Alert chime when brand-new candidate Flag arrives!
        const actionable = (data.flag_alerts || []).filter(a => a.flag_status === 'pending_confirm' || a.flag_status === 'submit_failed');
        for (const a of actionable) {
          const key = `${a.project_id}:${a.flag}:${a.flag_status}`;
          if (!this._seenFlagKeys[key]) {
            this._seenFlagKeys[key] = true;
            if (Object.keys(this._seenFlagKeys).length > 1 || this.view === 'warroom') {
              this.playFlagChime();
            }
          }
        }
        // Update browser tab title badge
        if (actionable.length > 0) {
          document.title = `🚩 [${actionable.length}个待确认Flag] Cairn CTF 指挥台`;
        } else if ((this.humanRequests || []).length > 0) {
          document.title = `🙋 [AI求助(${this.humanRequests.length})] Cairn CTF 工作台`;
        } else {
          document.title = this.view === 'warroom' ? '📺 War Room · Cairn CTF 观战大屏' : 'Cairn · CTF 人机协同工作台';
        }
      } catch (e) {
        if (!silent) console.error('loadWarroom failed:', e);
      } finally {
        if (!silent) this.warroomLoading = false;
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

    // ── Concurrency Sliders + Live Hardware Estimate ──
    openConcurrencyModal() {
      this.limitsDraft = { ...(this.warroom.limits || { max_running_projects: 4, max_project_workers: 2, max_workers: 8 }) };
      this.showConcurrencyModal = true;
      this.loadRuntimeLimits();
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
      let label = '负载健康 · 安全畅跑';
      if (ratio >= 95 || est > total) {
        level = 'overload';
        label = `过载风险 · 预计 ${est}GB 超出宿主机 ${total}GB（建议 ≤${recProj} 题 / ${recWorkers} 路）`;
      } else if (ratio >= 72 || cpuRatio > 1.25) {
        level = 'warn';
        label = `高负载提示 · 预计 ${est}GB / ${total}GB（请留意内存余量）`;
      } else {
        label = `负载健康 · 预计峰值 ${est}GB / ${total}GB（${cpus}核，推荐 ≤${recProj} 题 / ${recWorkers} 路）`;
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
        this.showConcurrencyModal = false;
        this.showToast(`并发配额已热生效：${res.limits.max_running_projects} 题并行 / 单题 ${res.limits.max_project_workers} / 全局 ${res.limits.max_workers}`);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.savingLimits = false;
      }
    },

    // ── Flag Confirm / Reject / Platform Submit / AI WP ──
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
        this.showToast('✅ 已确认 Flag 正确（AK），AI 正在后台按赛事模板自动撰写 WriteUp！');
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

    async submitFlagToPlatform(projectId, flag) {
      if (!projectId || this.flagBusyId) return;
      this.flagBusyId = projectId;
      try {
        const res = await this.api('POST', `/ciscn/projects/${encodeURIComponent(projectId)}/flag/submit`, { flag });
        if (res.status === 'correct') {
          this.showToast(`🎯 平台验证通过！正在自动生成 WriteUp...`);
        } else if (res.status === 'wrong') {
          this.showToast(`平台返回 Flag 错误：${res.message}`, 'error');
        } else {
          this.showToast(res.message || '平台提交未完成，请手动提交', 'error');
        }
        await this.loadWarroom(true);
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
      this.showToast('已触发决策层 AI 按赛事模板重新生成 WriteUp...');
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

    // ── Competition & Platform Automation Modal ──
    openCompModal(comp = null) {
      const target = comp || this.activeCompetitionObj();
      if (target) {
        this.editCompetition(target);
      } else {
        this.resetCompetitionForm();
      }
      this.sniffResult = null;
      this.showCompModal = true;
    },

    resetCompetitionForm() {
      const active = this.activeCompetitionObj();
      this.compForm = {
        id: '',
        name: '',
        flag_regex: '(?:CISCN|ciscn|flag|FLAG|ctf|CTF|DASCTF|QWB)\\{[^}\\r\\n]{3,160}\\}',
        compliance_mode: 'manual',
        platform_type: 'none',
        platform_config: { url: '', token: '', cookie: '', game_id: '' },
        wp_template: active?.wp_template || '',
      };
      this.sniffResult = null;
    },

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
        this.showToast(`赛事「${res.name}」配置已保存（${this.complianceLabel(res.compliance_mode)}）`);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.savingComp = false;
      }
    },

    async deleteCompetitionById(compId) {
      if (!compId || compId === 'default_ctf') return;
      if (!confirm('确认删除该赛事配置？（已有题目不会被删除）')) return;
      try {
        await this.api('DELETE', `/ciscn/competitions/${encodeURIComponent(compId)}`);
        await this.loadWarroom(true);
        this.resetCompetitionForm();
        this.showToast('赛事已删除');
      } catch (e) {
        this.showToast(e.message, 'error');
      }
    },

    async runPlatformSniff() {
      const cid = this.compForm.id || this.warroom.active_competition_id || 'default_ctf';
      if (this.sniffingPlatform) return;
      this.sniffingPlatform = true;
      try {
        // Save compliance/platform settings first if editing
        if (this.compForm.name) {
          await this.api('POST', '/ciscn/competitions', this.compForm);
        }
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
      const cid = this.compForm.id || this.warroom.active_competition_id || 'default_ctf';
      if (this.syncingPlatform) return;
      this.syncingPlatform = true;
      try {
        if (this.compForm.name) {
          await this.api('POST', '/ciscn/competitions', this.compForm);
        }
        const res = await this.api(
          'POST',
          `/ciscn/competitions/${encodeURIComponent(cid)}/platform/sync?auto_start=${this.syncAutoStart ? 'true' : 'false'}`
        );
        this.showToast(`同步成功：拉取 ${res.fetched} 题，新建 ${res.created_count} 题，跳过已有 ${res.skipped_existing} 题`);
        await this.loadProjects();
        await this.loadWarroom(true);
      } catch (e) {
        this.showToast(e.message, 'error');
      } finally {
        this.syncingPlatform = false;
      }
    },

    async startChallengeContainer(projectId) {
      try {
        const res = await this.api('POST', `/ciscn/projects/${encodeURIComponent(projectId)}/platform/start-container`);
        if (res.ok) {
          this.showToast(`动态靶机已启动：${res.address || res.message}`);
          await this.loadWarroom(true);
        } else {
          this.showToast(res.message || '启动失败', 'error');
        }
      } catch (e) {
        this.showToast(e.message, 'error');
      }
    },

    exportCompetitionAll(compId) {
      const cid = compId || this.warroom.active_competition_id || 'default_ctf';
      window.open(`/ciscn/competitions/${encodeURIComponent(cid)}/export-all`, '_blank');
    },

    // ── Embedded Co-op Slide-Over Drawer (Shared Browser + WebSocket PTY Terminal) ──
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
        if (action !== 'stop') {
          this.browserIframeKey += 1;
        }
        this.showToast(action === 'stop' ? '共享浏览器已停止' : '共享浏览器已就绪（支持人机共用登录态 & CDP）');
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
            background: '#0b1120',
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
          setTimeout(() => {
            try { fitAddon.fit(); } catch {}
          }, 80);
        }
        term.onData((data) => {
          if (this._termWs && this._termWs.readyState === WebSocket.OPEN) {
            this._termWs.send(data);
          }
        });
        term.onResize(({ cols, rows }) => {
          if (this._termWs && this._termWs.readyState === WebSocket.OPEN) {
            this._termWs.send(JSON.stringify({ type: 'resize', cols, rows }));
          }
        });
        this._xterm = term;
        this._xtermFit = fitAddon;
        if (typeof ResizeObserver !== 'undefined') {
          this._termResizeObs = new ResizeObserver(() => {
            try { this._xtermFit?.fit(); } catch {}
          });
          this._termResizeObs.observe(mount);
        }
      } else {
        this._xterm.reset();
        try { this._xtermFit?.fit(); } catch {}
      }

      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${proto}//${window.location.host}/ciscn/ws/terminal/${encodeURIComponent(target)}`;
      this.terminalStatus = 'connecting';
      this._xterm.writeln(`\x1b[36m[Cairn Co-op Terminal] Connecting to ${target === 'host' ? 'Kali Host' : 'Container ' + target}...\x1b[0m`);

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
      ws.onmessage = (ev) => {
        if (typeof ev.data === 'string') {
          this._xterm.write(ev.data);
        }
      };
      ws.onerror = () => {
        this._xterm.writeln('\r\n\x1b[31m[WebSocket error]\x1b[0m');
      };
      ws.onclose = () => {
        this.terminalStatus = 'disconnected';
        this._xterm.writeln('\r\n\x1b[33m[Session closed — click 重连 to reopen]\x1b[0m');
      };
    },
  };
};
