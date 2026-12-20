// Exam presence page. All URLs are relative: the page is served at /presence/ through the proxy.
var examSelect = document.getElementById("exam");
var numberInput = document.getElementById("number");
var sheetInput = document.getElementById("sheet");
var message = document.getElementById("message");
var rows = document.getElementById("rows");

function show(text) {
  message.textContent = text;
}

function expired() {
  message.textContent = "Your session expired. ";
  var link = document.createElement("a");
  link.href = "/login";
  link.textContent = "Log in again";
  message.appendChild(link);
}

// fetch with JSON; returns {status, data}
function api(path, options) {
  return fetch(path, Object.assign({ credentials: "same-origin", headers: { "Accept": "application/json" } }, options))
    .then(function (response) {
      if (response.status === 401) {
        expired();
        throw new Error("expired");
      }
      if (response.status === 204) {
        return { status: 204, data: null };
      }
      return response.json().then(function (data) {
        return { status: response.status, data: data };
      });
    });
}

function failed(error) {
  if (error.message !== "expired") {
    show("The server can not be reached.");
  }
}

function loadExams() {
  api("api/exams").then(function (result) {
    if (result.status !== 200) {
      show(result.data.error);
      return;
    }
    result.data.forEach(function (exam) {
      var option = document.createElement("option");
      option.value = exam.id;
      option.textContent = exam.course + " – " + exam.date;
      examSelect.appendChild(option);
    });
    if (result.data.length === 0) {
      show("No exam has printed sheets.");
    }
    loadList();
  }).catch(failed);
}

function loadList() {
  rows.textContent = "";
  if (!examSelect.value) {
    return;
  }
  api("api/exams/" + examSelect.value + "/attendances").then(function (result) {
    result.data.forEach(function (item) {
      var row = document.createElement("tr");
      [item.student_number, item.sheet_id, item.registered_at].forEach(function (value) {
        var cell = document.createElement("td");
        cell.textContent = value;
        row.appendChild(cell);
      });
      var last = document.createElement("td");
      var button = document.createElement("button");
      button.type = "button";
      button.textContent = "Remove";
      button.addEventListener("click", function () {
        removeAttendance(item);
      });
      last.appendChild(button);
      row.appendChild(last);
      rows.appendChild(row);
    });
  }).catch(failed);
}

function removeAttendance(item) {
  if (!confirm("Remove student " + item.student_number + " from this exam?")) {
    return;
  }
  api("api/attendances/" + item.id, { method: "DELETE" }).then(function (result) {
    show(result.status === 204 ? "Removed student " + item.student_number + "." : result.data.error);
    loadList();
  }).catch(failed);
}

function register() {
  if (!examSelect.value) {
    show("Choose an exam.");
    return;
  }
  api("api/exams/" + examSelect.value + "/attendances", {
    method: "POST",
    headers: { "Accept": "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ student_number: numberInput.value, sheet_id: sheetInput.value })
  }).then(function (result) {
    if (result.status === 201) {
      show("Registered student " + result.data.student_number + " with sheet " + result.data.sheet_id + ".");
      numberInput.value = "";
      sheetInput.value = "";
      loadList();
    } else {
      show(result.data.error);
    }
  }).catch(failed);
}

function startScanner() {
  if (typeof Html5QrcodeScanner === "undefined") {
    return;
  }
  var scanner = new Html5QrcodeScanner("reader",
    { fps: 10, qrbox: 200, formatsToSupport: [Html5QrcodeSupportedFormats.QR_CODE] }, false);
  scanner.render(function (text) {
    // the QR code of a page is "<sheet id>:<page>"; the sheet id is what is registered
    sheetInput.value = text.split(":")[0];
  }, function () {});
}

document.getElementById("register").addEventListener("click", register);
examSelect.addEventListener("change", loadList);
loadExams();
startScanner();
