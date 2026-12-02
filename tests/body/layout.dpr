{ Prints the record sizes and field offsets of RS.Body in the order of
  rs_layout_sizes in stub_body.c, one per line, for tests/test_match.py. }
program layout;

{$IFDEF FPC}{$MODE DELPHI}{$ENDIF}
{$APPTYPE CONSOLE}

uses
  RS.Body;

var
  Info: TRSStatusInfo;
  Body: TRSBody;
begin
  WriteLn(SizeOf(TRSPose));
  WriteLn(SizeOf(TRSWrench));
  WriteLn(SizeOf(TRSPathPoint));
  WriteLn(SizeOf(TRSWrenchPoint));
  WriteLn(SizeOf(TRSCaps));
  WriteLn(SizeOf(TRSStatusInfo));
  WriteLn(SizeOf(TRSBody));
  WriteLn(NativeUInt(@Info.Progress) - NativeUInt(@Info));
  WriteLn(NativeUInt(@Info.Reason) - NativeUInt(@Info));
  WriteLn(NativeUInt(@Body.Context) - NativeUInt(@Body));
  WriteLn(NativeUInt(@@Body.Locate) - NativeUInt(@Body));
  WriteLn(NativeUInt(@@Body.Status) - NativeUInt(@Body));
end.
