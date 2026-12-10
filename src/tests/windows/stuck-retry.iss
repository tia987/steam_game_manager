; A repack-like installer that hangs, the way an unpacker short of memory
; does, unless its "Limit installer to 2 GB of RAM usage" box (on a page of
; its own, unticked) is ticked. CI runs it silently through the store's own
; install code: the store must notice the stall, stop it, start it again with
; its pages shown, tick the box, press through and finish.
[Setup]
AppName=NSGM Stuck Retry Test
AppVersion=1.0
DefaultDirName={autopf}\NSGMStuckRetryTest
PrivilegesRequired=lowest
OutputDir=out
OutputBaseFilename=stuck-retry-test
Uninstallable=no
DisableDirPage=yes
DisableProgramGroupPage=yes

[Files]
Source: "stuck-retry.iss"; DestDir: "{app}"

[Code]
var
  RamBox: TNewCheckBox;

procedure InitializeWizard();
var
  Page: TWizardPage;
begin
  Page := CreateCustomPage(wpWelcome, 'Options', 'Choose how to install');
  RamBox := TNewCheckBox.Create(Page);
  RamBox.Parent := Page.Surface;
  RamBox.Caption := 'Limit installer to 2 GB of RAM usage';
  RamBox.Width := Page.SurfaceWidth;
  RamBox.Checked := False;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    if not RamBox.Checked then
      while True do
        Sleep(1000);          { stuck, writing nothing, the processor idle }
  end;
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\ram-limit-was-on.txt'), 'yes', False);
end;
