(function () {
    'use strict';

    const sidebar = document.getElementById('sidebar');
    const overlay = document.getElementById('mobile-overlay');
    const menuToggle = document.getElementById('menu-toggle');

    function toggleSidebar(force) {
        if (!sidebar || !overlay) return;
        const isActive = force !== undefined ? force : !sidebar.classList.contains('active');
        sidebar.classList.toggle('active', isActive);
        overlay.classList.toggle('active', isActive);
        document.body.style.overflow = isActive ? 'hidden' : '';
        if (menuToggle) menuToggle.setAttribute('aria-expanded', String(isActive));
    }

    if (menuToggle) {
        menuToggle.addEventListener('click', function () { toggleSidebar(); });
    }
    if (overlay) {
        overlay.addEventListener('click', function () { toggleSidebar(false); });
    }

    const modal = document.getElementById('sourcesModal');
    const openBtn = document.getElementById('sources-open');
    const closeBtn = document.getElementById('sources-close');
    const dialog = document.getElementById('sources-dialog');

    function openModal() {
        if (!modal) return;
        modal.classList.add('active');
        toggleSidebar(false);
        if (closeBtn) closeBtn.focus();
    }
    function closeModal() {
        if (!modal) return;
        modal.classList.remove('active');
    }

    if (openBtn) openBtn.addEventListener('click', openModal);
    if (closeBtn) closeBtn.addEventListener('click', closeModal);
    if (modal) {
        modal.addEventListener('click', function (event) {
            if (event.target === modal) closeModal();
        });
    }
    if (dialog) {
        dialog.addEventListener('click', function (event) { event.stopPropagation(); });
    }
    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && modal && modal.classList.contains('active')) {
            closeModal();
        }
    });

    const muniForm = document.getElementById('muniForm');
    const muniSelect = document.querySelector('#muniForm select[name="municipality"]');
    if (muniForm && muniSelect) {
        muniSelect.addEventListener('change', function () { muniForm.submit(); });
    }
})();
