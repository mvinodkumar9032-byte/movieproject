/* ==========================================================================
   MOVIE MAGIC — Interactive Frontend Logic
   Connects all UI components directly to Flask REST API endpoints.
   ========================================================================== */

window.MovieMagic = (() => {
  function showToast(message, type = "info") {
    let stack = document.getElementById("toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "toast-stack";
      stack.className = "toast-stack";
      document.body.appendChild(stack);
    }
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateY(8px)";
      setTimeout(() => toast.remove(), 250);
    }, 3800);
  }

  async function apiFetch(url, options = {}) {
    const config = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const resp = await fetch(url, config);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  function formatINR(value) {
    return "₹" + Number(value || 0).toLocaleString("en-IN", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Mobile nav toggle
  function initNav() {
    const btn = document.getElementById("mobile-nav-toggle");
    const links = document.getElementById("nav-links");
    if (btn && links) {
      btn.addEventListener("click", () => links.classList.toggle("open"));
    }
    const logoutBtn = document.getElementById("btn-logout");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await apiFetch("/api/auth/logout", { method: "POST" });
          window.location.href = "/";
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  }

  // Homepage spotlight carousel & live movie filters
  function initHomePage(spotlights = []) {
    // Spotlight rotator
    if (spotlights.length > 1) {
      let idx = 0;
      const titleEl = document.getElementById("hero-title");
      const tagEl = document.getElementById("hero-tagline");
      const metaEl = document.getElementById("hero-meta");
      const bookBtn = document.getElementById("hero-book-btn");
      const posterImg = document.getElementById("hero-poster-img");
      const ratingEl = document.getElementById("hero-poster-rating");
      const capTitle = document.getElementById("hero-cap-title");
      const capSub = document.getElementById("hero-cap-sub");
      const dots = document.querySelectorAll(".hero-dot");

      function renderSlide(i) {
        const m = spotlights[i];
        if (!m) return;
        idx = i;
        if (titleEl) titleEl.innerHTML = `<span class="gradient-text">${escapeHtml(m.title)}</span>`;
        if (tagEl) tagEl.textContent = m.tagline || "";
        if (metaEl) {
          metaEl.innerHTML = [
            `<span class="pill pill-gold">★ ${m.rating}/10</span>`,
            `<span class="pill">${escapeHtml(m.language)}</span>`,
            `<span class="pill">${m.duration_mins} mins</span>`,
            ...(m.formats || []).slice(0, 2).map((f) => `<span class="pill">${escapeHtml(f)}</span>`),
          ].join("");
        }
        if (bookBtn) bookBtn.href = `/movies/${encodeURIComponent(m.movie_id)}`;
        if (posterImg) posterImg.src = m.poster_url;
        if (ratingEl) ratingEl.textContent = `★ ${m.rating} · ${escapeHtml(m.certification)}`;
        if (capTitle) capTitle.textContent = m.title;
        if (capSub) capSub.textContent = (m.genre || []).join(" · ");
        dots.forEach((d, dIdx) => d.classList.toggle("active", dIdx === i));
      }

      dots.forEach((d, i) => d.addEventListener("click", () => renderSlide(i)));
      setInterval(() => renderSlide((idx + 1) % spotlights.length), 6500);
    }

    // Live filter search
    const qInput = document.getElementById("filter-q");
    const langSel = document.getElementById("filter-language");
    const genreSel = document.getElementById("filter-genre");
    const fmtSel = document.getElementById("filter-format");
    const resetBtn = document.getElementById("filter-reset");
    const grid = document.getElementById("now-showing-grid");
    const countEl = document.getElementById("now-showing-count");

    if (!grid) return;

    function buildMovieCard(m) {
      const genres = (m.genre || []).slice(0, 2).join(" • ");
      const formats = (m.formats || []).slice(0, 3).map((f) => `<span class="pill">${escapeHtml(f)}</span>`).join("");
      return `
        <article class="movie-card">
          <a href="/movies/${encodeURIComponent(m.movie_id)}" class="movie-poster">
            <img src="${escapeHtml(m.poster_url)}" alt="${escapeHtml(m.title)} poster" loading="lazy" />
            <span class="poster-cert">${escapeHtml(m.certification)}</span>
            <span class="poster-rating">★ ${escapeHtml(m.rating)}</span>
            <div class="poster-overlay-action">${formats}</div>
          </a>
          <div class="movie-body">
            <h3 class="movie-title">${escapeHtml(m.title)}</h3>
            <div class="movie-meta">${escapeHtml(genres)} · ${escapeHtml(m.language)} · ${m.duration_mins}m</div>
            <div class="movie-actions">
              <a href="/movies/${encodeURIComponent(m.movie_id)}" class="btn btn-primary btn-sm" style="flex:1;">Book Tickets</a>
            </div>
          </div>
        </article>`;
    }

    let timer;
    async function applyFilters() {
      const params = new URLSearchParams({ status: "now_showing" });
      if (qInput?.value.trim()) params.set("q", qInput.value.trim());
      if (langSel?.value && langSel.value !== "all") params.set("language", langSel.value);
      if (genreSel?.value && genreSel.value !== "all") params.set("genre", genreSel.value);
      if (fmtSel?.value && fmtSel.value !== "all") params.set("format", fmtSel.value);

      try {
        const data = await apiFetch(`/api/movies?${params.toString()}`);
        if (countEl) countEl.textContent = `${data.count} movie${data.count === 1 ? "" : "s"}`;
        if (!data.movies.length) {
          grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">No movies match your filters. Try clearing a filter.</div>`;
        } else {
          grid.innerHTML = data.movies.map(buildMovieCard).join("");
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    }

    qInput?.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(applyFilters, 220);
    });
    [langSel, genreSel, fmtSel].forEach((el) => el?.addEventListener("change", applyFilters));
    resetBtn?.addEventListener("click", () => {
      if (qInput) qInput.value = "";
      if (langSel) langSel.value = "all";
      if (genreSel) genreSel.value = "all";
      if (fmtSel) fmtSel.value = "all";
      applyFilters();
    });
  }

  // Movie detail page: dynamic showtimes by date/city + review form
  function initMovieDetail(movieId) {
    let selectedDate = document.querySelector(".date-chip.active")?.dataset.date || "";
    const citySel = document.getElementById("show-city-filter");
    const fmtSel = document.getElementById("show-format-filter");
    const container = document.getElementById("showtimes-container");

    async function loadShows() {
      if (!container) return;
      container.innerHTML = `<div class="empty-state">Loading available showtimes…</div>`;
      const params = new URLSearchParams({ movie_id: movieId });
      if (selectedDate) params.set("date", selectedDate);
      if (citySel?.value && citySel.value !== "all") params.set("city", citySel.value);
      if (fmtSel?.value && fmtSel.value !== "all") params.set("format", fmtSel.value);

      try {
        const data = await apiFetch(`/api/shows?${params.toString()}`);
        if (!data.shows.length) {
          container.innerHTML = `<div class="empty-state">No shows scheduled for this date & filter. Try another day or city.</div>`;
          return;
        }
        const byTheatre = {};
        data.shows.forEach((s) => {
          if (!byTheatre[s.theatre_id]) {
            byTheatre[s.theatre_id] = {
              name: s.theatre_name,
              city: s.city,
              address: s.theatre_address,
              shows: [],
            };
          }
          byTheatre[s.theatre_id].shows.push(s);
        });

        container.innerHTML = Object.values(byTheatre)
          .map((th) => {
            const buttons = th.shows
              .map((sh) => {
                const cls =
                  sh.availability_label === "Sold Out"
                    ? "soldout"
                    : sh.availability_label === "Filling Fast"
                    ? "filling"
                    : "";
                return `
                  <a href="/book/${encodeURIComponent(sh.show_id)}" class="showtime-btn ${cls}" title="${escapeHtml(sh.availability_label)} · ${sh.available_count} seats left">
                    <span class="st-time">${escapeHtml(sh.show_time)}</span>
                    <span class="st-meta">${escapeHtml(sh.format)} · ${formatINR(sh.pricing.standard)}+</span>
                  </a>`;
              })
              .join("");
            return `
              <div class="theatre-show-card">
                <div>
                  <h3 style="margin:0 0 0.2rem;font-family:var(--font-display);">${escapeHtml(th.name)}</h3>
                  <div class="movie-meta">${escapeHtml(th.city)} · ${escapeHtml(th.address || "")}</div>
                </div>
                <div class="showtime-list">${buttons}</div>
              </div>`;
          })
          .join("");
      } catch (err) {
        container.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
      }
    }

    document.querySelectorAll(".date-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll(".date-chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        selectedDate = chip.dataset.date;
        loadShows();
      });
    });
    citySel?.addEventListener("change", loadShows);
    fmtSel?.addEventListener("change", loadShows);
    loadShows();

    // Trailer modal
    const openTrailer = document.getElementById("btn-trailer");
    const trailerModal = document.getElementById("trailer-modal");
    const closeTrailer = document.getElementById("close-trailer");
    openTrailer?.addEventListener("click", () => trailerModal?.classList.add("open"));
    closeTrailer?.addEventListener("click", () => trailerModal?.classList.remove("open"));
    trailerModal?.addEventListener("click", (e) => {
      if (e.target === trailerModal) trailerModal.classList.remove("open");
    });

    // Review submission
    const reviewForm = document.getElementById("review-form");
    const reviewList = document.getElementById("reviews-list");
    reviewForm?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(reviewForm);
      try {
        const res = await apiFetch(`/api/movies/${encodeURIComponent(movieId)}/reviews`, {
          method: "POST",
          body: JSON.stringify({
            user_name: fd.get("user_name"),
            rating: Number(fd.get("rating")),
            comment: fd.get("comment"),
          }),
        });
        showToast(res.message, "success");
        const r = res.review;
        const stars = "★".repeat(r.rating) + "☆".repeat(5 - r.rating);
        const card = document.createElement("div");
        card.className = "panel-card";
        card.style.marginBottom = "0.85rem";
        card.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.35rem;">
            <strong>${escapeHtml(r.user_name)}</strong>
            <span style="color:var(--gold);letter-spacing:1px;">${stars}</span>
          </div>
          <p style="margin:0;color:var(--text-muted);">${escapeHtml(r.comment)}</p>`;
        const empty = reviewList.querySelector(".empty-state");
        if (empty) empty.remove();
        reviewList.prepend(card);
        const ratingBadge = document.getElementById("movie-agg-rating");
        if (ratingBadge) ratingBadge.textContent = `★ ${res.movie_rating}/10`;
        reviewForm.reset();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  // Interactive Seat Selection & Checkout
  function initBookingPage(showId) {
    const mapRoot = document.getElementById("seat-map-root");
    const selectedSeats = new Map(); // seat_id -> {price, tier}
    let recommendedSet = new Set();
    let appliedPromo = "";
    let appliedDiscount = 0;
    let paymentMethod = "UPI";

    const seatsEl = document.getElementById("summary-seats");
    const subEl = document.getElementById("summary-subtotal");
    const discRow = document.getElementById("summary-discount-row");
    const discEl = document.getElementById("summary-discount");
    const feeEl = document.getElementById("summary-fee");
    const taxEl = document.getElementById("summary-tax");
    const totalEl = document.getElementById("summary-total");
    const payBtn = document.getElementById("btn-confirm-booking");
    const promoMsg = document.getElementById("promo-msg");

    function updateSummary() {
      const list = Array.from(selectedSeats.keys()).sort();
      const subtotal = Array.from(selectedSeats.values()).reduce((sum, x) => sum + Number(x.price), 0);
      const count = list.length;
      const fee = count * 28;
      const tax = Number((fee * 0.18).toFixed(2));
      const discount = count > 0 ? Math.min(appliedDiscount, subtotal) : 0;
      const total = Math.max(0, subtotal - discount + fee + tax);

      if (seatsEl) seatsEl.textContent = count ? list.join(", ") : "None selected";
      if (subEl) subEl.textContent = formatINR(subtotal);
      if (discRow) discRow.classList.toggle("hidden", discount <= 0);
      if (discEl) discEl.textContent = "-" + formatINR(discount);
      if (feeEl) feeEl.textContent = formatINR(fee);
      if (taxEl) taxEl.textContent = formatINR(tax);
      if (totalEl) totalEl.textContent = formatINR(total);
      if (payBtn) {
        payBtn.disabled = count === 0;
        payBtn.textContent = count ? `Confirm & Pay ${formatINR(total)}` : "Select Seats to Continue";
      }
    }

    function renderGrid(seatGrid) {
      const grouped = [];
      let lastTier = null;
      seatGrid.forEach((row) => {
        if (row.tier !== lastTier) {
          grouped.push(
            `<div class="seat-tier-divider"><span>${escapeHtml(row.tier.toUpperCase())} ${
              row.tier === "vip" ? "RECLINERS" : row.tier === "premium" ? "LOUNGE" : "CLASSIC"
            }</span><span>${formatINR(row.price)}</span></div>`
          );
          lastTier = row.tier;
        }
        const mid = Math.floor(row.seats.length / 2);
        const colsHtml = row.seats
          .map((s, idx) => {
            const aisle = idx === mid ? `<div class="aisle-gap"></div>` : "";
            const isSel = selectedSeats.has(s.seat_id);
            const isRec = recommendedSet.has(s.seat_id) && !isSel;
            return `${aisle}<button type="button" class="seat-btn tier-${s.tier} ${s.status === "booked" ? "booked" : ""} ${
              isSel ? "selected" : ""
            } ${isRec ? "recommended" : ""}" data-seat="${s.seat_id}" data-tier="${s.tier}" data-price="${s.price}" ${
              s.status === "booked" ? "disabled" : ""
            } title="${s.seat_id} · ${s.tier.toUpperCase()} · ${formatINR(s.price)}">${s.col}</button>`;
          })
          .join("");
        grouped.push(
          `<div class="seat-row"><span class="row-label">${row.row}</span>${colsHtml}<span class="row-label">${row.row}</span></div>`
        );
      });
      mapRoot.innerHTML = grouped.join("");

      mapRoot.querySelectorAll(".seat-btn:not(.booked)").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sid = btn.dataset.seat;
          if (selectedSeats.has(sid)) {
            selectedSeats.delete(sid);
            btn.classList.remove("selected");
          } else {
            if (selectedSeats.size >= 8) {
              showToast("You can select up to 8 seats per booking.", "error");
              return;
            }
            selectedSeats.set(sid, { tier: btn.dataset.tier, price: Number(btn.dataset.price) });
            btn.classList.add("selected");
            btn.classList.remove("recommended");
          }
          appliedPromo = "";
          appliedDiscount = 0;
          if (promoMsg) promoMsg.textContent = "";
          updateSummary();
        });
      });
    }

    let cachedGrid = [];
    async function loadShow() {
      try {
        const data = await apiFetch(`/api/shows/${encodeURIComponent(showId)}`);
        cachedGrid = data.seat_grid;
        renderGrid(cachedGrid);
        updateSummary();
      } catch (err) {
        mapRoot.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
      }
    }
    loadShow();

    // Smart Best-Seat Recommendation
    document.getElementById("btn-smart-pick")?.addEventListener("click", async () => {
      const count = Number(document.getElementById("smart-count")?.value || 2);
      const pref = document.getElementById("smart-pref")?.value || "center";
      try {
        const rec = await apiFetch(`/api/shows/${encodeURIComponent(showId)}/recommend-seats?count=${count}&preference=${pref}`);
        if (!rec.seats || !rec.seats.length) {
          showToast(rec.reason || "No contiguous block found.", "error");
          return;
        }
        selectedSeats.clear();
        recommendedSet = new Set(rec.seats);
        rec.seats.forEach((sid) => {
          selectedSeats.set(sid, { tier: rec.tier, price: Number(rec.unit_price) });
        });
        renderGrid(cachedGrid);
        updateSummary();
        showToast(`Smart Pick selected ${rec.seats.join(", ")} — ${rec.reason}`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Promo code apply
    document.getElementById("btn-apply-promo")?.addEventListener("click", async () => {
      const code = (document.getElementById("promo-input")?.value || "").trim().toUpperCase();
      const subtotal = Array.from(selectedSeats.values()).reduce((sum, x) => sum + Number(x.price), 0);
      if (!selectedSeats.size) {
        showToast("Please select seats before applying a promo code.", "error");
        return;
      }
      try {
        const res = await apiFetch("/api/promo/validate", {
          method: "POST",
          body: JSON.stringify({ code, subtotal, seat_count: selectedSeats.size }),
        });
        appliedPromo = res.promo_code;
        appliedDiscount = Number(res.discount);
        if (promoMsg) {
          promoMsg.style.color = "#6ee7a0";
          promoMsg.textContent = `Applied ${res.promo_code}: saved ${formatINR(res.discount)} (${res.promo_label})`;
        }
        updateSummary();
      } catch (err) {
        appliedPromo = "";
        appliedDiscount = 0;
        if (promoMsg) {
          promoMsg.style.color = "#ff8a99";
          promoMsg.textContent = err.message;
        }
        updateSummary();
      }
    });

    // Payment method switcher
    document.querySelectorAll(".pay-option").forEach((opt) => {
      opt.addEventListener("click", () => {
        document.querySelectorAll(".pay-option").forEach((o) => o.classList.remove("active"));
        opt.classList.add("active");
        paymentMethod = opt.dataset.method;
      });
    });

    // Submit booking
    document.getElementById("checkout-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!selectedSeats.size) {
        showToast("Select at least one seat first.", "error");
        return;
      }
      const fd = new FormData(e.target);
      payBtn.disabled = true;
      payBtn.textContent = "Locking Seats & Dispatching SNS…";
      try {
        const res = await apiFetch("/api/bookings", {
          method: "POST",
          body: JSON.stringify({
            show_id: showId,
            seats: Array.from(selectedSeats.keys()),
            customer_name: fd.get("customer_name"),
            customer_email: fd.get("customer_email"),
            customer_phone: fd.get("customer_phone"),
            promo_code: appliedPromo,
            payment_method: paymentMethod,
          }),
        });
        showToast(res.message, "success");
        window.location.href = res.ticket_url;
      } catch (err) {
        showToast(err.message, "error");
        await loadShow();
      }
    });
  }

  // Cancel booking button handler (My Bookings & Ticket page)
  function initCancelButtons() {
    document.querySelectorAll("[data-cancel-booking]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const bid = btn.dataset.cancelBooking;
        if (!confirm("Cancel this booking and release the seats back to inventory?")) return;
        btn.disabled = true;
        try {
          const res = await apiFetch(`/api/bookings/${encodeURIComponent(bid)}/cancel`, { method: "POST" });
          showToast(res.message, "success");
          setTimeout(() => window.location.reload(), 700);
        } catch (err) {
          showToast(err.message, "error");
          btn.disabled = false;
        }
      });
    });
  }

  // Auth page (Login / Register)
  function initAuthForm(mode, nextUrl) {
    const form = document.getElementById("auth-form");
    if (!form) return;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const endpoint = mode === "register" ? "/api/auth/register" : "/api/auth/login";
      const payload = Object.fromEntries(fd.entries());
      const btn = form.querySelector("button[type=submit]");
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch(endpoint, { method: "POST", body: JSON.stringify(payload) });
        showToast(res.message, "success");
        window.location.href = res.user.role === "admin" && nextUrl === "/" ? "/admin" : nextUrl || "/";
      } catch (err) {
        showToast(err.message, "error");
        if (btn) btn.disabled = false;
      }
    });
  }

  // Admin Dashboard
  function initAdminDashboard() {
    const tabs = document.querySelectorAll(".tab-btn");
    const panels = document.querySelectorAll(".tab-panel");
    tabs.forEach((t) => {
      t.addEventListener("click", () => {
        tabs.forEach((x) => x.classList.remove("active"));
        panels.forEach((p) => p.classList.add("hidden"));
        t.classList.add("active");
        document.getElementById(`panel-${t.dataset.tab}`)?.classList.remove("hidden");
      });
    });

    async function loadStats() {
      const data = await apiFetch("/api/admin/stats");
      const k = data.kpis;
      document.getElementById("kpi-revenue").textContent = formatINR(k.total_revenue);
      document.getElementById("kpi-bookings").textContent = k.confirmed_bookings;
      document.getElementById("kpi-movies").textContent = k.active_movies;
      document.getElementById("kpi-occupancy").textContent = `${k.avg_occupancy}%`;
      document.getElementById("kpi-sns").textContent = k.notifications_sent;

      const revChart = document.getElementById("chart-revenue");
      const maxRev = Math.max(1, ...(data.revenue_by_movie || []).map((x) => x.revenue));
      revChart.innerHTML = (data.revenue_by_movie || []).length
        ? data.revenue_by_movie
            .map(
              (m) => `
            <div class="bar-row">
              <div class="bar-label"><span>${escapeHtml(m.title)} (${m.tickets} tix)</span><strong>${formatINR(m.revenue)}</strong></div>
              <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, (m.revenue / maxRev) * 100)}%"></div></div>
            </div>`
            )
            .join("")
        : `<div class="movie-meta">No confirmed bookings yet.</div>`;

      const cityChart = document.getElementById("chart-city");
      cityChart.innerHTML = (data.occupancy_by_city || [])
        .map(
          (c) => `
          <div class="bar-row">
            <div class="bar-label"><span>${escapeHtml(c.city)}</span><strong>${c.avg_occupancy}%</strong></div>
            <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, c.avg_occupancy)}%;background:linear-gradient(90deg,var(--sky),var(--emerald));"></div></div>
          </div>`
        )
        .join("");
    }

    async function loadMovies() {
      const data = await apiFetch("/api/movies");
      const sel = document.getElementById("show-movie-select");
      if (sel) sel.innerHTML = data.movies.map((m) => `<option value="${m.movie_id}">${escapeHtml(m.title)}</option>`).join("");
      const tbody = document.getElementById("admin-movies-tbody");
      tbody.innerHTML = data.movies
        .map(
          (m) => `
        <tr>
          <td><strong>${escapeHtml(m.title)}</strong><div class="movie-meta">${escapeHtml(m.language)} · ${m.duration_mins}m</div></td>
          <td>${escapeHtml((m.genre || []).join(", "))}</td>
          <td><span class="pill ${m.status === "now_showing" ? "pill-green" : "pill-gold"}">${escapeHtml(m.status.replace("_", " "))}</span></td>
          <td>★ ${m.rating}</td>
          <td><button class="btn btn-danger btn-sm" data-del-movie="${m.movie_id}">Delete</button></td>
        </tr>`
        )
        .join("");
      tbody.querySelectorAll("[data-del-movie]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          if (!confirm("Delete this movie and all its scheduled shows?")) return;
          await apiFetch(`/api/movies/${btn.dataset.delMovie}`, { method: "DELETE" });
          showToast("Movie deleted.", "success");
          refreshAll();
        })
      );
    }

    async function loadTheatres() {
      const data = await apiFetch("/api/theatres");
      const sel = document.getElementById("show-theatre-select");
      if (sel) sel.innerHTML = data.theatres.map((t) => `<option value="${t.theatre_id}">${escapeHtml(t.name)} (${escapeHtml(t.city)})</option>`).join("");
      const tbody = document.getElementById("admin-theatres-tbody");
      tbody.innerHTML = data.theatres
        .map(
          (t) => `
        <tr>
          <td><strong>${escapeHtml(t.name)}</strong><div class="movie-meta">${escapeHtml(t.address)}</div></td>
          <td>${escapeHtml(t.city)}</td>
          <td>${(t.screens || []).length} screens</td>
          <td>${escapeHtml((t.amenities || []).slice(0, 3).join(", "))}</td>
          <td><button class="btn btn-danger btn-sm" data-del-theatre="${t.theatre_id}">Delete</button></td>
        </tr>`
        )
        .join("");
      tbody.querySelectorAll("[data-del-theatre]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          if (!confirm("Delete this theatre and its shows?")) return;
          await apiFetch(`/api/theatres/${btn.dataset.delTheatre}`, { method: "DELETE" });
          showToast("Theatre deleted.", "success");
          refreshAll();
        })
      );
    }

    async function loadShows() {
      const data = await apiFetch("/api/shows");
      const tbody = document.getElementById("admin-shows-tbody");
      tbody.innerHTML = data.shows
        .slice(0, 40)
        .map(
          (s) => `
        <tr>
          <td><strong>${escapeHtml(s.movie_title || s.movie_id)}</strong><div class="movie-meta">${escapeHtml(s.format)}</div></td>
          <td>${escapeHtml(s.theatre_name || s.theatre_id)}<div class="movie-meta">${escapeHtml(s.screen_name)}</div></td>
          <td>${escapeHtml(s.show_date)} · ${escapeHtml(s.show_time)}</td>
          <td>${s.booked_count}/${s.total_seats} (${s.occupancy_pct}%)</td>
          <td><button class="btn btn-danger btn-sm" data-del-show="${s.show_id}">Remove</button></td>
        </tr>`
        )
        .join("");
      tbody.querySelectorAll("[data-del-show]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/shows/${btn.dataset.delShow}`, { method: "DELETE" });
          showToast("Show removed & SNS alert logged.", "success");
          refreshAll();
        })
      );
    }

    async function loadBookings() {
      const data = await apiFetch("/api/bookings?scope=all");
      const tbody = document.getElementById("admin-bookings-tbody");
      tbody.innerHTML = data.bookings.length
        ? data.bookings
            .map(
              (b) => `
          <tr>
            <td><strong>${escapeHtml(b.booking_code)}</strong><div class="movie-meta">${escapeHtml(b.customer_email)}</div></td>
            <td>${escapeHtml(b.movie_title)}<div class="movie-meta">${escapeHtml(b.show_date)} · ${escapeHtml(b.show_time)}</div></td>
            <td>${escapeHtml((b.seats || []).join(", "))}</td>
            <td>${formatINR(b.total_amount)}</td>
            <td><span class="pill ${b.status === "confirmed" ? "pill-green" : "pill-red"}">${escapeHtml(b.status)}</span></td>
            <td>${
              b.status === "confirmed"
                ? `<button class="btn btn-danger btn-sm" data-adm-cancel="${b.booking_id}">Cancel</button>`
                : `<a class="btn btn-secondary btn-sm" href="/tickets/${b.booking_id}">View</a>`
            }</td>
          </tr>`
            )
            .join("")
        : `<tr><td colspan="6" class="movie-meta">No bookings recorded yet.</td></tr>`;

      tbody.querySelectorAll("[data-adm-cancel]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          if (!confirm("Cancel booking and release seats?")) return;
          await apiFetch(`/api/bookings/${btn.dataset.admCancel}/cancel`, { method: "POST" });
          showToast("Booking cancelled.", "success");
          refreshAll();
        })
      );
    }

    async function loadNotifications() {
      const data = await apiFetch("/api/admin/notifications");
      const tbody = document.getElementById("admin-sns-tbody");
      tbody.innerHTML = data.notifications
        .map(
          (n) => `
        <tr>
          <td><span class="pill pill-sky">${escapeHtml(n.event_type)}</span></td>
          <td><strong>${escapeHtml(n.subject)}</strong><div class="movie-meta">${escapeHtml(n.message)}</div></td>
          <td>${escapeHtml(n.recipient)}</td>
          <td><span class="pill ${n.delivery_mode === "aws_sns" ? "pill-green" : "pill-gold"}">${escapeHtml(n.delivery_mode)}</span></td>
          <td class="movie-meta">${escapeHtml(n.message_id)}</td>
        </tr>`
        )
        .join("");
    }

    async function refreshAll() {
      try {
        await Promise.all([loadStats(), loadMovies(), loadTheatres(), loadShows(), loadBookings(), loadNotifications()]);
      } catch (err) {
        showToast(err.message, "error");
      }
    }

    // Forms
    document.getElementById("form-add-movie")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(e.target).entries());
      try {
        const res = await apiFetch("/api/movies", { method: "POST", body: JSON.stringify(payload) });
        showToast(res.message, "success");
        e.target.reset();
        refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("form-add-theatre")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(e.target).entries());
      try {
        const res = await apiFetch("/api/theatres", { method: "POST", body: JSON.stringify(payload) });
        showToast(res.message, "success");
        e.target.reset();
        refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("form-add-show")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(e.target).entries());
      try {
        const res = await apiFetch("/api/shows", { method: "POST", body: JSON.stringify(payload) });
        showToast(res.message, "success");
        e.target.reset();
        refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("form-sns-broadcast")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(e.target).entries());
      try {
        const res = await apiFetch("/api/admin/notifications/broadcast", { method: "POST", body: JSON.stringify(payload) });
        showToast(res.message, "success");
        e.target.reset();
        refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-reset-demo")?.addEventListener("click", async () => {
      if (!confirm("Reset local demo data back to fresh seed records?")) return;
      try {
        const res = await apiFetch("/api/admin/reset-demo", { method: "POST" });
        showToast(res.message, "success");
        refreshAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    const showDateInput = document.querySelector('#form-add-show input[name="show_date"]');
    if (showDateInput && !showDateInput.value) {
      const d = new Date();
      showDateInput.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }

    refreshAll();
  }

  document.addEventListener("DOMContentLoaded", () => {
    initNav();
    initCancelButtons();
  });

  return {
    showToast,
    apiFetch,
    initHomePage,
    initMovieDetail,
    initBookingPage,
    initAuthForm,
    initAdminDashboard,
  };
})();
