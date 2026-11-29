// Recovery codes helpers (#809, #991): Copy, and the gate on "I've saved them". Download .txt is a plain link (it works without this
// script). Until the codes have been downloaded or copied the "I've saved them" box stays disabled, so Continue can't be reached.
(function () {
  var pre = document.querySelector("[data-codes]");
  if (!pre) return;
  var text = function () { return pre.textContent.trim() + "\n"; };
  var copy = document.querySelector("[data-codes-copy]"), dl = document.querySelector("[data-codes-download]");
  var tick = document.querySelector("[data-codes-saved]"), go = document.querySelector("[data-codes-continue]");
  var hint = document.querySelector("[data-codes-hint]");
  var kept = false;
  function sync() {
    if (tick) tick.disabled = !kept;
    if (go) {
      go.disabled = !(kept && tick && tick.checked);
      go.classList.toggle("btn-primary", !go.disabled);
      go.classList.toggle("btn-ghost", go.disabled);
    }
    if (hint) hint.hidden = kept;
  }
  function saved() { kept = true; sync(); }
  if (tick) { tick.addEventListener("change", sync); sync(); }
  if (dl) dl.addEventListener("click", saved);
  if (copy && navigator.clipboard) {
    copy.hidden = false;
    copy.addEventListener("click", function () {
      navigator.clipboard.writeText(text()).then(function () { copy.textContent = "Copied"; saved(); });
    });
  }
})();
