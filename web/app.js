"use strict"

const byId = (id) => document.getElementById(id)
function readBootstrap() {
  const fragment = new URLSearchParams(location.hash.slice(1))
  if (!fragment.has("token")) return null
  const token = fragment.get("token")
  history.replaceState(history.state, "", location.pathname)
  return token
}

const question = byId("question")
const source = byId("source")
const model = byId("model")
const customURL = byId("custom-url")
const sourceConfirm = byId("source-confirm")
const liveConsent = byId("live-consent")
const jobForm = byId("job-form")
const historyPanel = byId("local-history")
const dialog = byId("action-dialog")
const synth = window.speechSynthesis

const stateNames = {
  queued: "Queued",
  running: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  canceled: "Canceled",
  interrupted: "Interrupted",
}
const stageNames = ["queued", "fetching", "answering", "complete"]
const dateFormatter = new Intl.DateTimeFormat(undefined, {
  month: "short", day: "numeric", year: "numeric",
  hour: "numeric", minute: "2-digit", second: "2-digit",
})

let session = null
let activeJob = null
let jobs = []
let olderJobs = []
let nextHistory = 50
let hasOlder = false
let hasMore = false
let listSignature = ""
let answerSignature = ""
let selectedCustomURL = ""
let pendingSubmission = null
let pendingRetry = null
let nextPoll = 0
let pollDelay = 700
let listVersion = 0
let selectionVersion = 0
let connectVersion = 0
let requestPending = false
let audio = null
let voiceState = "idle"
let confirmAction = null
let dialogTrigger = null
let dialogBusy = false

async function request(path, data) {
  const headers = { Accept: "application/json" }
  const options = { headers, credentials: "same-origin", cache: "no-store" }
  if (data !== undefined) {
    options.method = "POST"
    headers["Content-Type"] = "application/json"
    if (session) headers["X-CSRF-Token"] = session.csrf
    options.body = JSON.stringify(data)
  }

  let response
  try {
    response = await fetch(path, options)
  } catch {
    throw new Error("The local Astra service could not be reached. Check Termux and try again.")
  }
  const body = await response.json().catch(() => null)
  if (!response.ok || !body) {
    const error = new Error(body?.error?.message || "The local request could not be completed.")
    error.status = response.status
    throw error
  }
  return body
}

function showMessage(id, message) {
  const element = byId(id)
  element.hidden = !message
  if (element.textContent !== message) element.textContent = message
}

function option(value, label) {
  const item = document.createElement("option")
  item.value = value
  item.textContent = label
  return item
}

function formatDate(value) {
  const date = new Date(value)
  return value && Number.isFinite(date.getTime()) ? dateFormatter.format(date) : "—"
}

function jobState(job) {
  return job?.error?.code === "interrupted" || job?.stage === "interrupted" ? "interrupted" : job?.state
}

function modeName(mode) {
  return mode === "live" ? "Live mode" : "Fixture mode · synthetic"
}

function isPending(job) {
  return job?.state === "queued" || job?.state === "running"
}

function renderMode() {
  const live = session.mode === "live"
  byId("mode-mark").dataset.mode = session.mode
  byId("mode-mark").textContent = modeName(session.mode)
  byId("mode-description").textContent = live
    ? "Read an official public source and use NVIDIA to prepare an answer."
    : "Try the full request flow with a synthetic excerpt and answer."
  byId("live-consent-field").hidden = !live
  liveConsent.disabled = !live
  liveConsent.required = live
}

function renderTranscript() {
  const ready = Boolean(question.value.trim())
  const status = byId("transcript-status")
  const message = ready ? "Transcript ready to review" : "Awaiting a question"
  if (status.textContent !== message) status.textContent = message
  status.dataset.ready = ready
}

function renderSource() {
  const custom = source.value === "custom"
  byId("custom-field").hidden = !custom
  customURL.disabled = !custom
  customURL.required = custom
  byId("check-url").disabled = !custom
  const target = custom ? selectedCustomURL : session.sources[source.value]?.url
  sourceConfirm.disabled = !target
  byId("source-preview").textContent = target || "Check the URL to see the approved address."
}

function clearApproval() {
  selectedCustomURL = ""
  sourceConfirm.checked = false
  liveConsent.checked = false
  showMessage("form-error", "")
  renderSource()
}

async function approveCustom() {
  if (!customURL.reportValidity()) return
  const entered = customURL.value.trim()
  selectedCustomURL = ""
  sourceConfirm.checked = false
  renderSource()
  const check = byId("check-url")
  check.disabled = true
  try {
    const data = await request("/api/source/approve", { source_id: "custom", source_url: entered })
    if (source.value === "custom" && entered === customURL.value.trim()) {
      selectedCustomURL = data.url
      showMessage("form-error", "")
      renderSource()
      sourceConfirm.focus()
    }
  } catch (error) {
    if (source.value === "custom" && entered === customURL.value.trim()) showMessage("form-error", error.message)
  } finally {
    check.disabled = source.value !== "custom"
  }
}

function renderElapsed() {
  if (!activeJob) return
  let milliseconds = activeJob.elapsed_ms
  if (isPending(activeJob) && activeJob.started_at) {
    milliseconds = Math.max(0, Date.now() - Date.parse(activeJob.started_at))
  }
  byId("job-elapsed").textContent = Number.isFinite(milliseconds) ? (milliseconds / 1000).toFixed(1) + " s" : "—"
}

function renderActivity(job) {
  const status = jobState(job) || "empty"
  byId("job-state").dataset.state = status
  const statusLabel = stateNames[status] || "No request"
  if (byId("job-state").textContent !== statusLabel) byId("job-state").textContent = statusLabel
  byId("activity-empty").hidden = Boolean(job)
  byId("activity-detail").hidden = !job
  if (!job) return

  const stage = stageNames.indexOf(job.stage)
  const terminal = stage < 0
  const completedSteps = job.evidence ? 2 : job.started_at ? 1 : 0
  document.querySelectorAll("#job-steps li").forEach((step, index) => {
    step.dataset.complete = terminal ? index < completedSteps : index < stage || job.state === "succeeded"
    if (index === stage && job.state !== "succeeded") step.setAttribute("aria-current", "step")
    else step.removeAttribute("aria-current")
  })

  byId("job-model").textContent = job.selected_model
  byId("job-updated").textContent = formatDate(job.updated_at)
  const modelTime = job.model_elapsed_ms
  byId("model-elapsed-label").hidden = !Number.isFinite(modelTime)
  showMessage("model-elapsed", Number.isFinite(modelTime) ? (modelTime / 1000).toFixed(1) + " s" : "")
  byId("job-retry-of").hidden = !job.retry_of
  byId("job-retry-label").hidden = !job.retry_of
  byId("job-retry-of").textContent = job.retry_of || ""
  const statusCode = job.error?.status
  const error = job.error?.message
  const retryAfter = job.error?.retry_after
  const errorText = [
    statusCode ? "HTTP " + statusCode : "",
    error,
    Number.isFinite(retryAfter) ? "Provider requested a " + retryAfter + "-second wait." : "",
  ].filter(Boolean).join(" · ")
  showMessage("job-error", errorText)
  byId("cancel-job").hidden = !isPending(job)
  byId("retry-job").hidden = !["failed", "canceled"].includes(job.state) || job.mode !== session.mode
  renderElapsed()
}

function sourceLink(job) {
  const data = job?.evidence
  if (!data?.url || data.synthetic || job.mode !== "live" || data.url !== job.source_url) return null
  try {
    const url = new URL(data.url)
    if (url.protocol === "https:" && !url.username && !url.password) return url.href
  } catch {
    return null
  }
  return null
}

function renderEvidence(job) {
  const data = job?.evidence
  const synthetic = data && (data.synthetic || job.mode === "fixture")
  showMessage("approved-url", !data && job?.mode === "live" ? job.source_url : "")
  byId("evidence-detail").hidden = !data
  byId("evidence-empty").hidden = Boolean(data)
  byId("evidence-id").hidden = !data
  if (!data) {
    byId("evidence-empty").textContent = job && !isPending(job)
      ? "No source excerpt was captured for this request."
      : "The excerpt from your selected source will appear here."
    return
  }

  byId("evidence-id").textContent = data.id
  byId("evidence-title").textContent = data.title
  byId("evidence-url").textContent = synthetic ? "Synthetic fixture" : data.url
  byId("evidence-status").textContent = synthetic ? "No network fetch" : "HTTP " + data.status
  byId("evidence-captured").textContent = formatDate(data.captured_at)
  byId("evidence-excerpt").textContent = data.excerpt

  const link = byId("open-source")
  const url = sourceLink(job)
  link.hidden = !url
  if (url) link.href = url
  else link.removeAttribute("href")
}

function addAnswerText(target, answer, evidence) {
  target.replaceChildren()
  const citation = evidence?.id === "S1" ? "[S1]" : ""
  if (!citation) {
    target.textContent = answer
    return
  }

  const clauses = answer.split(citation)
  for (const [index, clause] of clauses.entries()) {
    if (index > 0) {
      const link = document.createElement("a")
      link.className = "citation"
      link.href = "#evidence-panel"
      link.textContent = citation
      link.setAttribute("aria-label", "Show source evidence S1")
      link.addEventListener("click", (event) => {
        event.preventDefault()
        byId("evidence-panel").focus()
      })
      target.append(link)
    }
    target.append(document.createTextNode(clause))
  }
}

function renderAnswer(job) {
  const signature = JSON.stringify([job?.id, job?.state, job?.answer, job?.evidence?.id])
  if (signature === answerSignature) return
  answerSignature = signature
  stopAudio("idle")
  showMessage("copy-status", "")
  byId("answer-mode").textContent = job ? modeName(job.mode) : ""
  showMessage("answer-question", job?.question || "")
  const target = byId("answer-text")
  const answer = job?.answer || ""
  target.dataset.result = Boolean(answer)
  byId("voice-panel").hidden = !answer

  if (answer) {
    addAnswerText(target, answer, job.evidence)
  } else {
    const statusMessage = {
      queued: "Your request is waiting to run.",
      running: "Your answer is being prepared.",
      canceled: "The request was canceled.",
      interrupted: "The request was interrupted before it could finish.",
      failed: "Astra could not verify an answer for this request.",
    }
    target.textContent = statusMessage[jobState(job)] || "Your answer will appear here after a request runs."
  }
  renderVoice()
}

function renderHistory() {
  if (historyPanel.hidden) return
  const seen = new Set()
  const allJobs = [...jobs, ...olderJobs].filter((job) => {
    if (seen.has(job.id)) return false
    seen.add(job.id)
    return true
  })
  const list = byId("history-list")
  const signature = JSON.stringify([activeJob?.id, allJobs.map((job) => [job.id, job.state, job.updated_at])])
  if (listSignature !== signature) {
    listSignature = signature
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.jobId : null
    list.replaceChildren()
    for (const job of allJobs) {
      const item = document.createElement("li")
      const button = document.createElement("button")
      button.type = "button"
      button.dataset.jobId = job.id
      if (job.id === activeJob?.id) button.setAttribute("aria-current", "true")
      const label = document.createElement("span")
      label.className = "history-question"
      label.textContent = job.question
      const details = document.createElement("span")
      details.className = "history-meta"
      details.textContent = [stateNames[jobState(job)], formatDate(job.created_at), modeName(job.mode)].join(" · ")
      button.append(label, details)
      item.append(button)
      list.append(item)
      if (job.id === focused) button.focus({ preventScroll: true })
    }
  }
  byId("history-empty").hidden = Boolean(allJobs.length)
  byId("more-history").hidden = !(olderJobs.length ? hasOlder : hasMore)
  byId("delete-history").disabled = !allJobs.length || jobs.some(isPending)
  byId("export-history").disabled = !allJobs.length
}

function viewJob(job, remember = true) {
  activeJob = job
  if (remember) history.replaceState(job ? { jobId: job.id } : null, "", location.pathname)
  renderActivity(job)
  renderEvidence(job)
  renderAnswer(job)
  renderHistory()
}

function rememberJob(job, isNew = false) {
  const index = jobs.findIndex((item) => item.id === job.id)
  if (index >= 0) jobs[index] = job
  else if (isNew) jobs = [job, ...jobs]
  olderJobs = olderJobs.map((item) => item.id === job.id ? job : item)
}

async function syncJobs(initial = false) {
  const version = ++listVersion
  const selection = selectionVersion
  const data = await request("/api/jobs")
  if (version !== listVersion) return false
  jobs = data.jobs
  hasMore = data.has_more
  let selected = activeJob?.id
  if (initial) selected = history.state?.jobId || jobs[0]?.id
  let detail = selected ? jobs.find((job) => job.id === selected) : null
  if (selected && !detail) {
    try {
      detail = (await request("/api/jobs/" + encodeURIComponent(selected))).job
    } catch (error) {
      if (error.status !== 404) throw error
      detail = initial ? jobs[0] : null
    }
  }
  if (version !== listVersion) return false
  if (selection !== selectionVersion) {
    renderHistory()
    return false
  }
  const changed = activeJob?.updated_at !== detail?.updated_at || activeJob?.state !== detail?.state
  viewJob(detail || null, initial || Boolean(selected))
  return changed
}

function stopPolling() {
  window.clearTimeout(nextPoll)
  nextPoll = 0
}

function schedulePolling(reset = false) {
  stopPolling()
  if (reset) pollDelay = 700
  if (document.hidden || !session || !isPending(activeJob) && !jobs.some(isPending)) return
  nextPoll = window.setTimeout(pollJobs, pollDelay)
}

async function pollJobs() {
  nextPoll = 0
  if (document.hidden) return
  try {
    const changed = await syncJobs()
    pollDelay = changed ? 700 : Math.min(4500, Math.round(pollDelay * 1.5))
    showMessage("connection-status", "")
  } catch (error) {
    pollDelay = Math.min(6000, pollDelay * 2)
    showMessage("connection-status", error.message)
    if (error.status === 403 || error.status === 401) return
  }
  schedulePolling()
}

function beginJob(job) {
  ++listVersion
  ++selectionVersion
  rememberJob(job, true)
  viewJob(job)
  schedulePolling(true)
}

async function submitJob(event) {
  event.preventDefault()
  if (requestPending) return
  const currentQuestion = question.value.trim()
  const target = source.value === "custom" ? selectedCustomURL : session.sources[source.value]?.url
  if (!currentQuestion || !target || !sourceConfirm.checked) {
    showMessage("form-error", "Review a question and confirm the approved source before running.")
    return
  }

  const selection = {
    question: currentQuestion,
    selected_model: model.value,
    source_id: source.value,
    source_url: target,
    live_consent: liveConsent.checked,
  }
  const signature = JSON.stringify(selection)
  if (pendingSubmission?.signature !== signature) {
    pendingSubmission = { signature, id: crypto.randomUUID() }
  }
  requestPending = true
  byId("run-job").disabled = true
  showMessage("form-error", "")
  try {
    const data = await request("/api/jobs", { ...selection, request_id: pendingSubmission.id })
    pendingSubmission = null
    if (question.value.trim() === currentQuestion) {
      question.value = ""
      sourceConfirm.checked = false
      liveConsent.checked = false
      renderTranscript()
    }
    beginJob(data.job)
    const landscape = matchMedia("(orientation: landscape) and (min-width: 611px)").matches
    byId("answer-heading").focus({ preventScroll: landscape })
  } catch (error) {
    showMessage("form-error", error.message)
  } finally {
    requestPending = false
    byId("run-job").disabled = false
  }
}

function localVoice() {
  const voices = synth?.getVoices().filter((voice) => voice.localService) || []
  const locales = [navigator.language, "en"]
  for (const locale of locales) {
    const exact = voices.find((voice) => voice.lang.toLowerCase() === locale.toLowerCase())
    if (exact) return exact
    const base = locale.split("-")[0].toLowerCase()
    const related = voices.find((voice) => voice.lang.split("-")[0].toLowerCase() === base)
    if (related) return related
  }
  return null
}

function renderVoice() {
  const voice = localVoice()
  let message = voice ? "Voice ready · offline operation unverified" : "Read-aloud unavailable · browser reports no eligible device voice"
  if (voiceState === "speaking") message = "Speaking · answer text above"
  if (voiceState === "interrupted") message = "Read-aloud interrupted"
  if (voiceState === "denied") message = "Read-aloud permission denied"
  showMessage("voice-status", message)
  byId("listen-button").disabled = !voice || voiceState === "speaking"
  byId("stop-speaking").disabled = voiceState !== "speaking"
}

function stopAudio(nextState) {
  if (audio) {
    audio = null
    synth.cancel()
  }
  voiceState = nextState
  renderVoice()
}

function speakAnswer() {
  const voice = localVoice()
  if (!voice || !activeJob?.answer) return
  const utterance = new SpeechSynthesisUtterance(activeJob.answer.replaceAll("[S1]", "source one"))
  utterance.voice = voice
  utterance.lang = voice.lang
  utterance.onend = () => {
    if (audio === utterance) stopAudio("idle")
  }
  utterance.onerror = (event) => {
    if (audio === utterance) stopAudio(event.error === "not-allowed" ? "denied" : "interrupted")
  }
  audio = utterance
  voiceState = "speaking"
  renderVoice()
  try {
    synth.speak(utterance)
  } catch {
    stopAudio("interrupted")
  }
}

async function copyAnswer() {
  const answer = activeJob?.answer
  if (!answer) return
  try {
    await navigator.clipboard.writeText(answer)
    showMessage("copy-status", "Copied")
  } catch {
    const range = document.createRange()
    range.selectNodeContents(byId("answer-text"))
    const selection = window.getSelection()
    selection.removeAllRanges()
    selection.addRange(range)
    showMessage("copy-status", "Answer selected for copying")
  }
}

function openDialog({ heading, description, label, checkbox, callback }) {
  byId("dialog-heading").textContent = heading
  byId("dialog-copy").textContent = description
  byId("dialog-action").textContent = label
  byId("dialog-confirm-field").hidden = !checkbox
  byId("dialog-confirm-label").textContent = checkbox || ""
  const confirmBox = byId("dialog-confirm")
  confirmBox.checked = false
  confirmBox.required = Boolean(checkbox)
  confirmAction = callback
  dialogTrigger = document.activeElement
  dialog.showModal()
  byId("dialog-cancel").focus()
}

async function cancelJob() {
  const job = activeJob
  if (!isPending(job)) return
  const button = byId("cancel-job")
  button.disabled = true
  try {
    const data = await request("/api/jobs/" + encodeURIComponent(job.id) + "/cancel", {})
    ++listVersion
    rememberJob(data.job)
    if (activeJob?.id === job.id) viewJob(data.job)
    schedulePolling()
  } catch (error) {
    showMessage("job-error", error.message)
  } finally {
    button.disabled = false
  }
}

function retryJob() {
  const job = activeJob
  if (!job) return
  const live = job.mode === "live"
  openDialog({
    heading: "Retry this request?",
    description: "Astra will create a new request using the saved question, source, and model.",
    label: "Start retry",
    checkbox: live ? "Allow the saved question and the public excerpt to be sent to NVIDIA." : null,
    callback: async () => {
      try {
        if (pendingRetry?.jobId !== job.id) pendingRetry = { jobId: job.id, id: crypto.randomUUID() }
        const data = await request("/api/jobs/" + encodeURIComponent(job.id) + "/retry", {
          request_id: pendingRetry.id,
          live_consent: live,
        })
        pendingRetry = null
        beginJob(data.job)
      } catch (error) {
        showMessage("job-error", error.message)
      }
    },
  })
}

async function openHistory() {
  historyPanel.hidden = false
  byId("show-history").setAttribute("aria-expanded", "true")
  renderHistory()
  byId("history-heading").focus()
  try {
    await syncJobs()
  } catch (error) {
    showMessage("history-status", error.message)
  }
}

async function selectSaved(event) {
  const item = event.target.closest("button[data-job-id]")
  if (!item) return
  const version = ++selectionVersion
  try {
    const data = await request("/api/jobs/" + encodeURIComponent(item.dataset.jobId))
    if (version !== selectionVersion) return
    rememberJob(data.job)
    viewJob(data.job)
    showMessage("history-status", "")
    byId("answer-text").scrollIntoView({ block: "nearest" })
    schedulePolling(true)
  } catch (error) {
    showMessage("history-status", error.message)
  }
}

async function loadOlder() {
  const button = byId("more-history")
  button.disabled = true
  try {
    const data = await request("/api/jobs?offset=" + nextHistory)
    olderJobs.push(...data.jobs)
    hasOlder = data.has_more
    nextHistory += 50
    renderHistory()
  } catch (error) {
    showMessage("history-status", error.message)
  } finally {
    button.disabled = false
  }
}

function exportHistory() {
  openDialog({
    heading: "Export local history?",
    description: "Your browser will save a JSON file with your saved questions, answers, and source evidence.",
    label: "Download JSON",
    callback: async () => {
      try {
        const data = await request("/api/history/export")
        const file = new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" })
        const url = URL.createObjectURL(file)
        const link = document.createElement("a")
        link.href = url
        link.download = "astra-history.json"
        link.click()
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
        showMessage("history-status", "Export prepared.")
      } catch (error) {
        showMessage("history-status", error.message)
      }
    },
  })
}

function deleteHistory() {
  openDialog({
    heading: "Delete all local history?",
    description: "This removes all saved requests, answers, and source evidence from Astra on this device.",
    label: "Delete history",
    checkbox: "I confirm that I want to delete this history.",
    callback: async () => {
      try {
        const data = await request("/api/history/delete", { confirm: true })
        ++listVersion
        ++selectionVersion
        jobs = []
        olderJobs = []
        nextHistory = 50
        hasOlder = false
        hasMore = false
        viewJob(null)
        stopPolling()
        showMessage("history-status", "Deleted " + data.deleted + " saved requests.")
      } catch (error) {
        showMessage("history-status", error.message)
      }
    },
  })
}

async function connect(token) {
  const version = ++connectVersion
  stopPolling()
  let details
  try {
    if (token) {
      try {
        details = await request("/api/session", { token })
      } catch (error) {
        if (![400, 401, 403, 409].includes(error.status)) throw error
        details = await request("/api/session")
      }
    } else {
      details = await request("/api/session")
    }
  } catch (error) {
    if (version !== connectVersion) return
    session = null
    byId("show-history").disabled = true
    byId("workspace-grid").hidden = true
    byId("mode-mark").dataset.mode = "blocked"
    byId("mode-mark").textContent = "Session required"
    const message = [400, 401, 403, 409].includes(error.status)
      ? "Open the private setup link shown in Termux to start your local session."
      : error.message
    showMessage("connection-status", message)
    return
  }

  if (version !== connectVersion) return
  session = details
  source.replaceChildren()
  model.replaceChildren()
  for (const [id, data] of Object.entries(session.sources)) source.append(option(id, data.title))
  source.append(option("custom", "Enter an approved URL"))
  for (const [id, label] of Object.entries(session.models)) model.append(option(id, label))
  if (session.sources["python-314"]) source.value = "python-314"
  model.value = session.default_model
  renderMode()
  clearApproval()
  byId("show-history").setAttribute("aria-expanded", String(!historyPanel.hidden))
  byId("show-history").setAttribute("aria-controls", historyPanel.id)
  byId("show-history").disabled = false
  byId("workspace-grid").hidden = false
  showMessage("connection-status", "")
  try {
    await syncJobs(true)
    schedulePolling()
  } catch (error) {
    showMessage("connection-status", error.message)
  }
}

question.addEventListener("input", () => {
  renderTranscript()
  liveConsent.checked = false
})
question.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.isComposing && (event.ctrlKey || event.metaKey)) {
    event.preventDefault()
    jobForm.requestSubmit()
  }
})
source.addEventListener("change", clearApproval)
customURL.addEventListener("input", clearApproval)
model.addEventListener("change", () => { liveConsent.checked = false })
byId("check-url").addEventListener("click", approveCustom)
jobForm.addEventListener("submit", submitJob)
byId("cancel-job").addEventListener("click", cancelJob)
byId("retry-job").addEventListener("click", retryJob)
byId("listen-button").addEventListener("click", speakAnswer)
byId("stop-speaking").addEventListener("click", () => stopAudio("interrupted"))
byId("copy-answer").addEventListener("click", copyAnswer)
byId("show-history").addEventListener("click", openHistory)
byId("close-history").addEventListener("click", () => {
  historyPanel.hidden = true
  byId("show-history").setAttribute("aria-expanded", "false")
  byId("show-history").focus()
})
byId("history-list").addEventListener("click", selectSaved)
byId("more-history").addEventListener("click", loadOlder)
byId("export-history").addEventListener("click", exportHistory)
byId("delete-history").addEventListener("click", deleteHistory)
byId("dialog-cancel").addEventListener("click", () => dialog.close())
dialog.addEventListener("close", () => {
  if (dialogTrigger?.isConnected) dialogTrigger.focus()
})
byId("dialog-form").addEventListener("submit", async (event) => {
  event.preventDefault()
  if (dialogBusy) return
  dialogBusy = true
  const action = confirmAction
  dialog.close()
  try {
    await action()
  } finally {
    dialogBusy = false
  }
})
document.addEventListener("visibilitychange", async () => {
  if (document.hidden) stopPolling()
  else if (session) {
    try {
      await syncJobs()
      showMessage("connection-status", "")
      schedulePolling(true)
    } catch (error) {
      showMessage("connection-status", error.message)
    }
  }
})
synth?.addEventListener("voiceschanged", renderVoice)
window.addEventListener("hashchange", () => {
  const token = readBootstrap()
  if (token) connect(token)
})
window.setInterval(() => {
  if (!document.hidden && isPending(activeJob)) renderElapsed()
}, 500)

connect(readBootstrap())
