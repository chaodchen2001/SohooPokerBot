window.dashboard = function () {
  return {
    tab: 'home',
    positions: ['UTG', 'HJ', 'CO', 'BTN', 'SB', 'BB'],
    streets: ['preflop', 'flop', 'turn', 'river', 'unknown'],
    overview: {
      totals: { hands: 0, net: 0, win_rate: 0, ai_decisions: 0, ai_fallbacks: 0, ai_cached: 0, total_tokens: 0, cost_cny: 0 },
      hero: { vpip: 0, pfr: 0, three_bet: 0, three_bet_hands: 0, three_bet_opportunities: 0, aggression: 0 },
      equity_curve: [],
      meta: {},
    },
    hands: [],
    totalHands: 0,
    page: 1,
    pages: 1,
    loading: false,
    detail: null,
    filters: { result: '', position: '', date_from: '', date_to: '', q: '' },
    logs: '',
    logsPath: '',
    logsTruncated: false,
    logUpdated: '',
    botStatus: { running: false, state: 'stopped', stale: false, pid: null, started_at: null, goal_hands: null, hands_played: 0 },
    toast: '',
    settings: {
      provider: 'deepseek', models: {}, api_keys: {}, has_api_key: {},
      timeout: 4.5, max_tokens: 128, thinking: false, providers: [],
    },
    currentModel: '',
    modelOptions: [],
    providerModels: {},
    apiKey: '',
    modelsMessage: '',
    modelsSourceNote: '',
    loadingModels: false,
    savingSettings: false,
    promptText: '',
    promptPath: '',
    promptMessage: '',
    savingPrompt: false,
    logTimer: null,

    async init() {
      await Promise.allSettled([this.loadOverview(), this.loadSettings(), this.loadPrompt(), this.loadLogs(), this.loadBotStatus()]);
      this.logTimer = setInterval(() => {
        if (this.tab === 'home') {
          this.loadLogs();
          this.loadBotStatus();
        }
      }, 1500);
    },

    async api(path, options = {}) {
      const opts = { ...options, headers: { Accept: 'application/json', ...(options.headers || {}) } };
      if (opts.body !== undefined && typeof opts.body !== 'string') {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(opts.body);
      }
      const res = await fetch(path, opts);
      let data = null;
      try { data = await res.json(); } catch (_) { data = null; }
      if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
      return data;
    },

    switchTab(name) {
      this.tab = name;
      if (name === 'history') this.loadHands(1);
      if (name === 'home') {
        this.loadBotStatus();
        this.$nextTick(() => { if (window.__sohooChart) window.__sohooChart.resize(); });
      }
    },

    async loadBotStatus() {
      try {
        this.botStatus = await this.api('/api/bot/status');
      } catch (e) {
        // Keep the last known state if a poll fails.
      }
    },

    botStatusDetail() {
      const s = this.botStatus || {};
      if (s.running) {
        const hands = (s.goal_hands ? (s.hands_played || 0) + '/' + s.goal_hands : (s.hands_played || 0));
        const age = s.heartbeat_age_seconds == null ? '—' : s.heartbeat_age_seconds;
        return 'PID ' + (s.pid || '?') + ' · 手数 ' + hands + ' · 心跳 ' + age + 's 前';
      }
      if (s.stale) return '心跳超时（可能异常退出）';
      if (s.ended_at) return '上次结束 ' + this.fmtTime(s.ended_at);
      return '当前没有 Bot 进程';
    },

    async loadOverview() {
      try {
        this.overview = await this.api('/api/overview');
        this.$nextTick(() => this.renderChart());
      } catch (e) {
        this.showToast('加载总览失败：' + e.message);
      }
    },

    renderChart() {
      if (!window.Chart || !this.$refs.equityChart) return;
      const canvas = this.$refs.equityChart;
      if (window.__sohooChart) {
        window.__sohooChart.destroy();
        window.__sohooChart = null;
      }
      const curve = this.overview.equity_curve || [];
      const ctx = canvas.getContext('2d');
      const gradient = ctx.createLinearGradient(0, 0, 0, canvas.height || 300);
      gradient.addColorStop(0, 'rgba(244, 201, 93, 0.35)');
      gradient.addColorStop(1, 'rgba(106, 76, 255, 0.03)');
      window.__sohooChart = new window.Chart(ctx, {
        type: 'line',
        data: {
          labels: curve.map((p) => '#' + p.hand_id),
          datasets: [{
            label: '累计净变化',
            data: curve.map((p) => p.cumulative_net),
            borderColor: '#f4c95d',
            backgroundColor: gradient,
            fill: true,
            borderWidth: 2,
            pointRadius: 0,
            pointHoverRadius: 4,
            tension: 0.2,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: { intersect: false, mode: 'index' },
          plugins: {
            legend: { display: false },
            tooltip: {
              callbacks: {
                title: (items) => {
                  const p = curve[items[0].dataIndex];
                  return p ? '#' + p.hand_id + ' · ' + this.fmtTime(p.started_at) : '';
                },
                label: (item) => '累计 ' + this.money(item.parsed.y, true),
              },
            },
          },
          scales: {
            x: {
              ticks: { color: '#a79cc8', maxTicksLimit: 7, maxRotation: 0 },
              grid: { color: 'rgba(255,255,255,.06)' },
            },
            y: {
              ticks: { color: '#a79cc8', callback: (v) => this.money(v) },
              grid: { color: 'rgba(255,255,255,.06)' },
            },
          },
        },
      });
    },

    async loadHands(page = 1) {
      this.loading = true;
      try {
        const params = new URLSearchParams({ page: String(page), page_size: '20' });
        if (this.filters.result) params.set('result', this.filters.result);
        if (this.filters.position) params.set('position', this.filters.position);
        if (this.filters.date_from) params.set('date_from', this.filters.date_from);
        if (this.filters.date_to) params.set('date_to', this.filters.date_to);
        if (this.filters.q) params.set('q', this.filters.q);
        const data = await this.api('/api/hands?' + params.toString());
        this.hands = data.items;
        this.totalHands = data.total;
        this.page = data.page;
        this.pages = data.pages;
      } catch (e) {
        this.showToast('加载历史失败：' + e.message);
      } finally {
        this.loading = false;
      }
    },

    resetFilters() {
      this.filters = { result: '', position: '', date_from: '', date_to: '', q: '' };
      this.loadHands(1);
    },

    async openHand(id) {
      try {
        this.detail = await this.api('/api/hands/' + id);
      } catch (e) {
        this.showToast('加载牌局失败：' + e.message);
      }
    },

    closeDetail() { this.detail = null; },

    actionsForStreet(street) {
      if (!this.detail || !this.detail.actions) return [];
      return this.detail.actions.filter((a) => a.street === street);
    },

    streetLabel(street) {
      return { preflop: '翻前', flop: '翻牌', turn: '转牌', river: '河牌', unknown: '未知' }[street] || street;
    },

    actionText(action) {
      if (!action) return '—';
      const who = action.is_hero ? 'Hero' : action.seat;
      const pos = action.position ? ' (' + action.position + ')' : '';
      return who + pos + ' ' + (action.raw_action || action.action || '—');
    },

    async loadLogs() {
      try {
        const data = await this.api('/api/logs/tail?max_bytes=1048576');
        this.logs = data.text || '';
        this.logsPath = data.path || '';
        this.logsTruncated = !!data.truncated;
        this.logUpdated = data.mtime ? '更新 ' + new Date(data.mtime * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
        this.$nextTick(() => {
          const el = this.$refs.logBox;
          if (el) el.scrollTop = el.scrollHeight;
        });
      } catch (e) {
        // Keep the last visible log if a poll fails.
      }
    },

    async loadSettings() {
      try {
        this.settings = await this.api('/api/settings');
        this.currentModel = (this.settings.models && this.settings.models[this.settings.provider]) || '';
        this.initModelOptions();
        if (this.settings.has_api_key && this.settings.has_api_key[this.settings.provider]) {
          this.refreshModels(false);
        }
      } catch (e) {
        this.showToast('加载设置失败：' + e.message);
      }
    },

    initModelOptions() {
      const options = {};
      (this.settings.providers || []).forEach((provider) => {
        const list = [...(provider.fallback_models || [])];
        const saved = this.settings.models && this.settings.models[provider.id];
        if (saved && !list.includes(saved)) list.unshift(saved);
        options[provider.id] = [...new Set(list)];
      });
      this.providerModels = options;
      this.modelOptions = options[this.settings.provider] || [];
      if (this.currentModel && !this.modelOptions.includes(this.currentModel)) {
        this.modelOptions.unshift(this.currentModel);
      }
    },

    providerChanged() {
      this.apiKey = '';
      this.modelsMessage = '';
      this.modelsSourceNote = '';
      this.currentModel = (this.settings.models && this.settings.models[this.settings.provider]) || '';
      this.initModelOptions();
      this.modelOptions = this.providerModels[this.settings.provider] || [];
      if (this.currentModel && !this.modelOptions.includes(this.currentModel)) this.modelOptions.unshift(this.currentModel);
      if (this.settings.has_api_key && this.settings.has_api_key[this.settings.provider]) {
        this.refreshModels(false);
      }
    },

    apiKeyPlaceholder() {
      const key = this.settings.api_keys && this.settings.api_keys[this.settings.provider];
      return this.settings.has_api_key && this.settings.has_api_key[this.settings.provider]
        ? '留空保留当前 Key'
        : '输入 API Key';
    },

    async refreshModels(notify = true) {
      this.loadingModels = true;
      this.modelsMessage = '';
      try {
        const body = { provider: this.settings.provider };
        if (this.apiKey.trim()) body.api_key = this.apiKey.trim();
        const data = await this.api('/api/models', { method: 'POST', body });
        this.providerModels[this.settings.provider] = data.models || [];
        this.modelOptions = data.models || [];
        if (this.currentModel && !this.modelOptions.includes(this.currentModel)) {
          this.modelOptions.unshift(this.currentModel);
        }
        this.modelsSourceNote = data.source === 'api'
          ? '来源：厂商 API 实时模型列表'
          : '来源：内置列表' + (data.warning ? '（' + data.warning + '）' : '');
        this.modelsMessage = data.warning || (notify ? '模型列表已刷新' : '');
      } catch (e) {
        if (notify) this.modelsMessage = e.message;
      } finally {
        this.loadingModels = false;
      }
    },

    async saveSettings() {
      this.savingSettings = true;
      this.modelsMessage = '';
      try {
        const body = {
          provider: this.settings.provider,
          model: this.currentModel,
          timeout: Number(this.settings.timeout),
          max_tokens: Number(this.settings.max_tokens),
          thinking: !!this.settings.thinking,
        };
        if (this.apiKey.trim()) body.api_key = this.apiKey.trim();
        this.settings = await this.api('/api/settings', { method: 'PUT', body });
        this.currentModel = (this.settings.models && this.settings.models[this.settings.provider]) || this.currentModel;
        this.apiKey = '';
        this.initModelOptions();
        this.modelsMessage = '设置已保存，下次启动 Bot 生效';
      } catch (e) {
        this.modelsMessage = e.message;
      } finally {
        this.savingSettings = false;
      }
    },

    async loadPrompt() {
      try {
        const data = await this.api('/api/prompt');
        this.promptText = data.text || '';
        this.promptPath = data.path || '';
      } catch (e) {
        this.promptMessage = '加载提示词失败：' + e.message;
      }
    },

    async savePrompt() {
      this.savingPrompt = true;
      this.promptMessage = '';
      try {
        const data = await this.api('/api/prompt', { method: 'PUT', body: { text: this.promptText } });
        this.promptText = data.text || this.promptText;
        this.promptPath = data.path || this.promptPath;
        this.promptMessage = '提示词已保存，下次启动 Bot 生效';
      } catch (e) {
        this.promptMessage = e.message;
      } finally {
        this.savingPrompt = false;
      }
    },

    fmt(value) {
      if (value === null || value === undefined || isNaN(Number(value))) return '—';
      return Number(value).toLocaleString('en-US', { maximumFractionDigits: 2 });
    },
    fmtInt(value) {
      return this.fmt(value);
    },
    money(value, signed = false) {
      if (value === null || value === undefined || isNaN(Number(value))) return '—';
      const n = Number(value);
      if (!isFinite(n)) return '—';
      const abs = Math.abs(n);
      const trim = (x, digits) => Number(x.toFixed(digits)).toString();
      let body;
      if (abs >= 1e9) {
        body = trim(abs / 1e9, 2) + 'b';
      } else if (abs >= 1e6) {
        body = trim(abs / 1e6, 2) + 'm';
      } else if (abs >= 1e3) {
        const k = abs / 1e3;
        if (Number(k.toFixed(1)) >= 1000) {
          body = trim(abs / 1e6, 2) + 'm';
        } else {
          body = trim(k, 1) + 'k';
        }
      } else {
        body = String(Math.round(abs));
      }
      if (n < 0) return '-' + body;
      return (signed && n > 0 ? '+' : '') + body;
    },
    fmtSigned(value) {
      if (value === null || value === undefined || isNaN(Number(value))) return '—';
      const n = Number(value);
      return (n > 0 ? '+' : '') + this.fmt(n);
    },
    fmtTime(value) {
      if (!value) return '—';
      const d = new Date(value);
      if (isNaN(d.getTime())) return String(value);
      return d.toLocaleString('zh-CN', { hour12: false });
    },
    pct(value) {
      if (value === null || value === undefined || isNaN(Number(value))) return '—';
      return (Number(value) * 100).toFixed(1) + '%';
    },
    barWidth(value) {
      return Math.max(0, Math.min(100, Number(value || 0) * 100)) + '%';
    },
    netClass(value) {
      const n = Number(value || 0);
      return n > 0.5 ? 'positive' : n < -0.5 ? 'negative' : 'neutral';
    },
    escapeHtml(text) {
      return String(text == null ? '' : text)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    },

    cardHtml(text, size = 'sm') {
      const suits = { c: '♣', d: '♦', h: '♥', s: '♠' };
      const tokens = String(text == null ? '' : text).trim().split(/\s+/).filter(Boolean);
      if (!tokens.length) return '—';
      return tokens.map((token) => {
        const match = token.match(/^(10|[2-9TJQKA])([cdhs])$/i);
        if (!match) return '<span class="card-unknown">' + this.escapeHtml(token) + '</span>';
        const rawRank = match[1].toUpperCase();
        const rank = rawRank === 'T' ? '10' : rawRank;
        const suit = match[2].toLowerCase();
        const fileRank = rawRank === '10' ? 'T' : rawRank;
        const label = rank + suits[suit];
        return '<img class="card-img ' + size + '" src="/cards/' + fileRank + suit +
          '.svg" alt="' + label + '" title="' + label + '" loading="lazy">';
      }).join('');
    },

    showToast(message) {
      this.toast = message;
      setTimeout(() => { this.toast = ''; }, 3500);
    },
  };
};
