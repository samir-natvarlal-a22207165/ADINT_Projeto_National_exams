// Exam presence page. All URLs are relative: the page is served at /presence/ through the proxy.
function show(text) {
  $("#message").text(text);
}

function expired() {
  var link = $("<a>").attr("href", "/login").text("Log in again");
  $("#message").text("Your session expired. ").append(link);
}

// error callback of every request: the server's message, or a generic one
function failed(xhr) {
  if (xhr.status === 401) {
    expired();
  } else if (xhr.responseJSON && xhr.responseJSON.error) {
    show(xhr.responseJSON.error);
  } else {
    show("The server can not be reached.");
  }
}

function loadExams() {
  $.ajax({
    url: "api/exams",
    type: "GET",
    dataType: "json",
    success: function (exams) {
      $.each(exams, function (i, exam) {
        $("<option>").val(exam.id).text(exam.course + " – " + exam.date).appendTo("#exam");
      });
      if (exams.length === 0) {
        show("No exam has printed sheets.");
      }
      loadList();
    },
    error: failed
  });
}

function loadList() {
  $("#rows").empty();
  if (!$("#exam").val()) {
    return;
  }
  $.ajax({
    url: "api/exams/" + $("#exam").val() + "/attendances",
    type: "GET",
    dataType: "json",
    success: function (items) {
      $.each(items, function (i, item) {
        var row = $("<tr>");
        $.each([item.student_number, item.sheet_id, item.registered_at], function (j, value) {
          $("<td>").text(value).appendTo(row);
        });
        var button = $("<button>").attr("type", "button").text("Remove").click(function () {
          removeAttendance(item);
        });
        $("<td>").append(button).appendTo(row);
        row.appendTo("#rows");
      });
    },
    error: failed
  });
}

function removeAttendance(item) {
  if (!confirm("Remove student " + item.student_number + " from this exam?")) {
    return;
  }
  $.ajax({
    url: "api/attendances/" + item.id,
    type: "DELETE",
    dataType: "json",
    success: function () {
      show("Removed student " + item.student_number + ".");
      loadList();
    },
    error: function (xhr) {
      failed(xhr);
      loadList();
    }
  });
}

function register() {
  if (!$("#exam").val()) {
    show("Choose an exam.");
    return;
  }
  $.ajax({
    url: "api/exams/" + $("#exam").val() + "/attendances",
    type: "POST",
    dataType: "json",
    contentType: "application/json",
    data: JSON.stringify({ student_number: $("#number").val(), sheet_id: $("#sheet").val().trim() }),
    success: function (attendance) {
      show("Registered student " + attendance.student_number + " with sheet " + attendance.sheet_id + ".");
      $("#number").val("");
      $("#sheet").val("");
      loadList();
    },
    error: failed
  });
}

function startScanner() {
  if (typeof Html5QrcodeScanner === "undefined") {
    return;
  }
  var scanner = new Html5QrcodeScanner("reader",
    { fps: 10, qrbox: 200, formatsToSupport: [Html5QrcodeSupportedFormats.QR_CODE] }, false);
  scanner.render(function (text) {
    // the QR code of a page is "<sheet id>:<page>"; the sheet id is what is registered
    $("#sheet").val(text.split(":")[0]);
  }, function () {});
}

$(document).ready(function () {
  $("#register").click(register);
  $("#exam").change(loadList);
  loadExams();
  startScanner();
});
