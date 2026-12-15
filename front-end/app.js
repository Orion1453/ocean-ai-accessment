/* Vue 3 no-build frontend for the Certificate Admin Console. */
(function () {
  'use strict';

  const ACTORS = [
    { token: 'alice-east-token', label: 'Alice (East)' },
    { token: 'bob-west-token', label: 'Bob (West)' },
  ];

  function makeIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return 'ui-' + window.crypto.randomUUID();
    }
    return 'ui-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
  }

  function errorMessage(error) {
    if (error && error.message) return error.message;
    return 'Request failed';
  }

  const { createApp } = Vue;

  createApp({
    data() {
      return {
        actors: ACTORS,
        actorToken: ACTORS[0].token,
        actorVersion: 0,
        listRequestId: 0,
        searchTimer: null,

        me: null,
        meLoading: true,
        meError: '',

        courses: [],
        coursesLoading: true,
        coursesError: '',

        search: '',
        sort: 'issue_date',
        order: 'desc',
        page: 1,
        pageSize: 20,
        total: 0,
        totalPages: 0,
        items: [],
        loading: true,
        listError: '',

        selectedCourseId: '',
        bulkKey: makeIdempotencyKey(),
        bulkSubmitting: false,
        bulkResult: null,
        bulkError: '',
        bulkMessage: '',

        detailId: null,
        detail: null,
        detailLoading: false,
        detailError: '',
        revoking: false,
        revokeError: '',

        exporting: false,
        exportError: '',
        exportMessage: '',
      };
    },

    mounted() {
      const saved = window.localStorage.getItem('ocean-ai-actor');
      if (ACTORS.some((actor) => actor.token === saved)) {
        this.actorToken = saved;
      }
      this.selectActor();
    },

    methods: {
      async requestJson(path, options) {
        const opts = options || {};
        const headers = Object.assign({}, opts.headers || {}, {
          'X-Actor-Token': this.actorToken,
        });
        const response = await fetch(path, Object.assign({}, opts, { headers }));
        const text = await response.text();
        let data = null;
        if (text) {
          try {
            data = JSON.parse(text);
          } catch (parseError) {
            data = null;
          }
        }
        if (!response.ok) {
          const message =
            data && data.error && data.error.message
              ? data.error.message
              : 'Request failed (' + response.status + ')';
          const error = new Error(message);
          error.status = response.status;
          error.code = data && data.error ? data.error.code : undefined;
          throw error;
        }
        return data;
      },

      clearSearchTimer() {
        if (this.searchTimer) {
          window.clearTimeout(this.searchTimer);
          this.searchTimer = null;
        }
      },

      resetActorState() {
        this.actorVersion += 1;
        this.listRequestId += 1;
        this.clearSearchTimer();

        this.me = null;
        this.meLoading = true;
        this.meError = '';

        this.courses = [];
        this.coursesLoading = true;
        this.coursesError = '';

        this.search = '';
        this.sort = 'issue_date';
        this.order = 'desc';
        this.page = 1;
        this.pageSize = 20;
        this.total = 0;
        this.totalPages = 0;
        this.items = [];
        this.loading = true;
        this.listError = '';

        this.selectedCourseId = '';
        this.bulkKey = makeIdempotencyKey();
        this.bulkSubmitting = false;
        this.bulkResult = null;
        this.bulkError = '';
        this.bulkMessage = '';

        this.detailId = null;
        this.detail = null;
        this.detailLoading = false;
        this.detailError = '';
        this.revoking = false;
        this.revokeError = '';

        this.exporting = false;
        this.exportError = '';
        this.exportMessage = '';
      },

      selectActor() {
        window.localStorage.setItem('ocean-ai-actor', this.actorToken);
        this.resetActorState();
        this.loadMe();
        this.loadCourses();
        this.loadCertificates();
      },

      onActorChange() {
        this.selectActor();
      },

      async loadMe() {
        const version = this.actorVersion;
        this.meLoading = true;
        this.meError = '';
        try {
          const data = await this.requestJson('/api/me');
          if (version !== this.actorVersion) return;
          this.me = data;
        } catch (error) {
          if (version !== this.actorVersion) return;
          this.meError = errorMessage(error);
        } finally {
          if (version === this.actorVersion) this.meLoading = false;
        }
      },

      async loadCourses() {
        const version = this.actorVersion;
        this.coursesLoading = true;
        this.coursesError = '';
        try {
          const data = await this.requestJson('/api/courses');
          if (version !== this.actorVersion) return;
          this.courses = data.courses || [];
          if (
            this.selectedCourseId &&
            !this.courses.some((course) => course.id === this.selectedCourseId)
          ) {
            this.selectedCourseId = '';
          }
        } catch (error) {
          if (version !== this.actorVersion) return;
          this.coursesError = errorMessage(error);
        } finally {
          if (version === this.actorVersion) this.coursesLoading = false;
        }
      },

      async loadCertificates() {
        const version = this.actorVersion;
        const requestId = ++this.listRequestId;
        this.loading = true;
        this.listError = '';
        this.items = [];
        const params = new URLSearchParams({
          search: this.search.trim(),
          page: String(this.page),
          page_size: String(this.pageSize),
          sort: this.sort,
          order: this.order,
        });
        try {
          const data = await this.requestJson('/api/certificates?' + params.toString());
          if (version !== this.actorVersion || requestId !== this.listRequestId) return;
          this.items = data.items || [];
          this.total = data.total || 0;
          this.totalPages = data.total_pages || 0;
          this.page = data.page || 1;
        } catch (error) {
          if (version !== this.actorVersion || requestId !== this.listRequestId) return;
          this.listError = errorMessage(error);
        } finally {
          if (version === this.actorVersion && requestId === this.listRequestId) {
            this.loading = false;
          }
        }
      },

      refreshList() {
        this.loadCertificates();
      },

      onSearchInput() {
        this.page = 1;
        this.clearSearchTimer();
        this.searchTimer = window.setTimeout(() => {
          this.searchTimer = null;
          this.loadCertificates();
        }, 350);
      },

      applySearch() {
        this.clearSearchTimer();
        this.page = 1;
        this.loadCertificates();
      },

      onFilterChange() {
        this.page = 1;
        this.loadCertificates();
      },

      goPage(page) {
        if (page < 1) return;
        if (this.totalPages > 0 && page > this.totalPages) return;
        this.page = page;
        this.loadCertificates();
      },

      onCourseChange() {
        if (this.bulkSubmitting) return;
        this.bulkKey = makeIdempotencyKey();
        this.bulkResult = null;
        this.bulkError = '';
        this.bulkMessage = '';
      },

      async submitBulkIssue() {
        if (this.bulkSubmitting) return;
        if (!this.selectedCourseId) {
          this.bulkError = 'Select a course first.';
          return;
        }
        const version = this.actorVersion;
        const courseId = this.selectedCourseId;
        const key = this.bulkKey;
        this.bulkSubmitting = true;
        this.bulkError = '';
        this.bulkMessage = '';
        this.bulkResult = null;
        try {
          const data = await this.requestJson('/api/certificates/bulk-issue', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'Idempotency-Key': key,
            },
            body: JSON.stringify({ course_id: courseId }),
          });
          if (version !== this.actorVersion) return;
          this.bulkResult = data;
          this.bulkMessage =
            data.summary.failed > 0
              ? 'Batch issue completed with failures.'
              : 'Batch issue completed.';
          this.bulkKey = makeIdempotencyKey();
          this.loadCertificates();
        } catch (error) {
          if (version !== this.actorVersion) return;
          this.bulkError = errorMessage(error);
        } finally {
          if (version === this.actorVersion) this.bulkSubmitting = false;
        }
      },

      openDetail(item) {
        this.detailId = item.id;
        this.loadDetail();
      },

      async loadDetail() {
        if (!this.detailId) return;
        const version = this.actorVersion;
        const id = this.detailId;
        this.detail = null;
        this.detailLoading = true;
        this.detailError = '';
        this.revokeError = '';
        try {
          const data = await this.requestJson('/api/certificates/' + id);
          if (version !== this.actorVersion || this.detailId !== id) return;
          this.detail = data;
        } catch (error) {
          if (version !== this.actorVersion || this.detailId !== id) return;
          this.detailError = errorMessage(error);
        } finally {
          if (version === this.actorVersion && this.detailId === id) {
            this.detailLoading = false;
          }
        }
      },

      closeDetail() {
        this.detailId = null;
        this.detail = null;
        this.detailLoading = false;
        this.detailError = '';
        this.revoking = false;
        this.revokeError = '';
      },

      async revokeDetail() {
        if (!this.detail || this.detail.status !== 'active' || this.revoking) return;
        const confirmed = window.confirm(
          'Revoke certificate ' + this.detail.serial_number + '? This cannot be undone.'
        );
        if (!confirmed) return;
        const version = this.actorVersion;
        const id = this.detail.id;
        this.revoking = true;
        this.revokeError = '';
        try {
          const data = await this.requestJson('/api/certificates/' + id + '/revoke', {
            method: 'POST',
          });
          if (version !== this.actorVersion || this.detailId !== id) return;
          this.detail = data;
          this.loadCertificates();
        } catch (error) {
          if (version !== this.actorVersion || this.detailId !== id) return;
          this.revokeError = errorMessage(error);
        } finally {
          if (version === this.actorVersion && this.detailId === id) {
            this.revoking = false;
          }
        }
      },

      async exportCsv() {
        if (this.exporting) return;
        const version = this.actorVersion;
        this.exporting = true;
        this.exportError = '';
        this.exportMessage = '';
        const params = new URLSearchParams({
          search: this.search.trim(),
          sort: this.sort,
          order: this.order,
        });
        try {
          const response = await fetch('/api/certificates/export?' + params.toString(), {
            headers: { 'X-Actor-Token': this.actorToken },
          });
          if (!response.ok) {
            let message = 'Export failed (' + response.status + ')';
            try {
              const data = await response.json();
              if (data && data.error && data.error.message) {
                message = data.error.message;
              }
            } catch (parseError) {
              // Keep the generic status error.
            }
            throw new Error(message);
          }
          const blob = await response.blob();
          if (version !== this.actorVersion) return;
          const url = URL.createObjectURL(blob);
          const link = document.createElement('a');
          link.href = url;
          link.download = 'certificates.csv';
          document.body.appendChild(link);
          link.click();
          link.remove();
          window.setTimeout(() => URL.revokeObjectURL(url), 1000);
          this.exportMessage = 'Exported certificates.csv';
        } catch (error) {
          if (version !== this.actorVersion) return;
          this.exportError = errorMessage(error);
        } finally {
          if (version === this.actorVersion) this.exporting = false;
        }
      },
    },
  }).mount('#app');
})();
