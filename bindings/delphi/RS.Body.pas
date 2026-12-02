{
  RS.Body - Robot Skills (RS) body adapter interface for Delphi, ABI version 1.

  A direct translation of include/rs_body.h (spec v0.2, "Body adapter").
  The record layouts match the C header with default alignment; the test
  suite checks the sizes and field offsets with Free Pascal in Delphi mode.

  Use it in either direction:
    - A robot written in Delphi exports a function named RS_BODY_ENTRY
      (rs_body_v1) that returns a PRSBody, so any RS plan engine can drive it.
    - A Delphi tool (such as a viewer) loads a body adapter DLL and calls it.

  Strings are UTF-8 (PAnsiChar holding UTF-8; use UTF8String to build them).
  Every procedural type is cdecl, to match the platform's C convention.

  Licence: Apache-2.0.
}
unit RS.Body;

{$IFDEF FPC}{$MODE DELPHI}{$ENDIF}
{$MINENUMSIZE 4}

interface

const
  RS_BODY_ABI_VERSION = 1;
  RS_BODY_ENTRY = 'rs_body_v1';

  { TRSResult }
  RS_OK              = 0;
  RS_ERR_UNSUPPORTED = 1;
  RS_ERR_ARGUMENT    = 2;
  RS_ERR_NOT_FOUND   = 3;
  RS_ERR_BUSY        = 4;
  RS_ERR_FAULT       = 5;

  { TRSTri }
  RS_FALSE   = 0;
  RS_TRUE    = 1;
  RS_UNKNOWN = 2;

  { TRSState }
  RS_RUNNING   = 0;
  RS_SUCCEEDED = 1;
  RS_FAILED    = 2;
  RS_IDLE      = 3;
  RS_HALTED    = 4;
  RS_FAULTED   = 5;

  { TRSEvent }
  RS_EVENT_NONE        = 0;
  RS_EVENT_LIMIT       = 1;
  RS_EVENT_SLIP        = 2;
  RS_EVENT_ROBOT_LIMIT = 3;
  RS_EVENT_LOST        = 4;
  RS_EVENT_UNREACHABLE = 5;
  RS_EVENT_OTHER       = 6;

type
  TRSResult = Int32;
  TRSTri    = Int32;
  TRSState  = Int32;
  TRSEvent  = Int32;
  TRSHandle = UInt32;
  PRSHandle = ^TRSHandle;
  PRSTri    = ^TRSTri;
  PPAnsiCharArray = ^PAnsiChar;

  TRSVec3 = array[0..2] of Double;
  TRSQuat = array[0..3] of Double;    { w, x, y, z }

  PRSPose = ^TRSPose;
  TRSPose = record
    Position: TRSVec3;                { m, world frame }
    Orientation: TRSQuat;             { unit quaternion w, x, y, z }
  end;

  PRSWrench = ^TRSWrench;
  TRSWrench = record
    Force: TRSVec3;                   { N }
    Torque: TRSVec3;                  { Nm }
  end;

  PRSPathPoint = ^TRSPathPoint;
  TRSPathPoint = record
    T: Double;                        { s from the start of the move }
    Position: TRSVec3;                { m, in the call's frame }
    Orientation: TRSQuat;
    Grip: Double;                     { gripper opening in m; negative leaves it unchanged }
  end;

  PRSWrenchPoint = ^TRSWrenchPoint;
  TRSWrenchPoint = record
    T: Double;
    Wrench: TRSWrench;
  end;

  PRSCaps = ^TRSCaps;
  TRSCaps = record
    Force: Double;                    { N; 0 = no cap from the skill }
    Torque: Double;                   { Nm }
    Speed: Double;                    { m/s }
  end;

  PRSStatusInfo = ^TRSStatusInfo;
  TRSStatusInfo = record
    State: TRSState;
    Event: TRSEvent;
    Progress: Double;                 { 0 to 1 }
    Reason: array[0..63] of AnsiChar; { UTF-8, NUL-terminated }
  end;

  { The ten body calls. Context is TRSBody.Context, passed back unchanged. }
  TRSLocate = function(Context: Pointer; Ref: PAnsiChar; Pose: PRSPose): TRSResult; cdecl;
  TRSEvaluate = function(Context: Pointer; Predicate: PAnsiChar; Args: PPAnsiCharArray;
    ArgCount: Int32; Answer: PRSTri): TRSResult; cdecl;
  TRSMove = function(Context: Pointer; Effector, Frame: PAnsiChar; Points: PRSPathPoint;
    Count: Int32; Caps: PRSCaps; Action: PRSHandle): TRSResult; cdecl;
  TRSGrasp = function(Context: Pointer; Hand, Ref: PAnsiChar; Caps: PRSCaps;
    Action: PRSHandle): TRSResult; cdecl;
  TRSRelease = function(Context: Pointer; Hand: PAnsiChar; Action: PRSHandle): TRSResult; cdecl;
  TRSApply = function(Context: Pointer; Hand, Frame: PAnsiChar; Points: PRSWrenchPoint;
    Count: Int32; Caps: PRSCaps; Action: PRSHandle): TRSResult; cdecl;
  TRSReadWrench = function(Context: Pointer; Hand: PAnsiChar; Wrench: PRSWrench): TRSResult; cdecl;
  TRSSay = function(Context: Pointer; Text: PAnsiChar; Action: PRSHandle): TRSResult; cdecl;
  TRSHalt = function(Context: Pointer; Action: TRSHandle): TRSResult; cdecl;
  TRSStatus = function(Context: Pointer; Action: TRSHandle; Info: PRSStatusInfo): TRSResult; cdecl;

  PRSBody = ^TRSBody;
  TRSBody = record
    AbiVersion: UInt32;               { RS_BODY_ABI_VERSION }
    Reserved: UInt32;                 { 0 }
    Context: Pointer;
    Locate: TRSLocate;
    Evaluate: TRSEvaluate;
    Move: TRSMove;
    Grasp: TRSGrasp;
    Release: TRSRelease;
    Apply: TRSApply;
    ReadWrench: TRSReadWrench;
    Say: TRSSay;
    Halt: TRSHalt;
    Status: TRSStatus;
  end;

  { The exported entry point: function rs_body_v1: PRSBody; cdecl; }
  TRSBodyEntry = function: PRSBody; cdecl;

implementation

end.
