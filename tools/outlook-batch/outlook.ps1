$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if ($request.action -eq 'convert') {
        $word = New-Object -ComObject Word.Application
        $document = $null
        try {
            $word.DisplayAlerts = 0
            $word.AutomationSecurity = 3
            $document = $word.Documents.Open($request.source, $false, $true)
            $document.WebOptions.Encoding = 65001
            $document.SaveAs2($request.destination, 10) # wdFormatFilteredHTML
        }
        finally {
            if ($null -ne $document) { $document.Close(0) }
            $word.Quit(0)
        }
        exit 0
    }

    $outlook = New-Object -ComObject Outlook.Application
    $account = $null
    foreach ($candidate in $outlook.Session.Accounts) {
        if ($candidate.SmtpAddress -eq $request.sender) {
            $account = $candidate
            break
        }
    }
    if ($null -eq $account) {
        throw "The selected address is not an account in the current Classic Outlook profile: $($request.sender)"
    }
    $sentFolder = $account.DeliveryStore.GetDefaultFolder(5) # olFolderSentMail
    if ($null -eq $sentFolder) { throw 'This Outlook account has no accessible Sent Items folder.' }

    $mail = $outlook.CreateItem(0)
    $mail.GetType().InvokeMember(
        'SendUsingAccount', [Reflection.BindingFlags]::SetProperty,
        $null, $mail, @($account)) | Out-Null
    if ($mail.SendUsingAccount.SmtpAddress -ne $request.sender) {
        throw "Outlook selected '$($mail.SendUsingAccount.SmtpAddress)' instead of '$($request.sender)'. No message was sent."
    }
    if ($request.action -eq 'check') { exit 0 }

    $mail.DeleteAfterSubmit = $false
    $mail.GetType().InvokeMember(
        'SaveSentMessageFolder', [Reflection.BindingFlags]::SetProperty,
        $null, $mail, @($sentFolder)) | Out-Null
    if ($mail.SaveSentMessageFolder.EntryID -ne $sentFolder.EntryID) {
        throw 'Outlook could not bind the Sent Items folder. No message was sent.'
    }
    $mail.To = $request.recipient
    $mail.Subject = $request.subject
    $mail.BodyFormat = 2
    foreach ($file in $request.attachments) {
        $null = $mail.Attachments.Add($file)
    }
    foreach ($picture in $request.images) {
        $attachment = $mail.Attachments.Add($picture.path)
        $null = $attachment.PropertyAccessor.SetProperty(
            'http://schemas.microsoft.com/mapi/proptag/0x3712001F', [string]$picture.cid)
    }
    $mail.HTMLBody = $request.body
    $mail.Save()
    if ($mail.SendUsingAccount.SmtpAddress -ne $request.sender) {
        throw "Outlook changed the sender to '$($mail.SendUsingAccount.SmtpAddress)'. No message was sent."
    }
    $mail.Send()
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
