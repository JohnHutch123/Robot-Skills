/*
 * rs_body.h - Robot Skills (RS) body adapter interface, ABI version 1.
 *
 * Spec v0.2, "Body adapter". A robot maker implements these ten calls once;
 * RS skills and the standard RS verb skills are built on top of them.
 *
 * Conventions
 *   - Plain C99, no enums in the ABI: every enumerated value is an int32_t
 *     with the constants below, so the layout is the same from C, Delphi,
 *     Python (ctypes) and other languages.
 *   - Calling convention: the platform's C convention (cdecl on 32-bit x86).
 *   - Strings are UTF-8 and NUL-terminated. They are valid only for the
 *     duration of the call; the adapter copies what it keeps. Arrays passed
 *     in are copied before the call returns.
 *   - Units are SI: metres, radians, seconds, newtons, newton-metres.
 *     Orientations are unit quaternions in the order w, x, y, z.
 *   - Poses returned by locate are in the robot's world frame. Paths and
 *     wrenches passed in are in the frame named by the call (an object or
 *     part reference such as "bottle.cap"), located when the call starts.
 *   - No call blocks. Movement, grasping, applying force and speaking start
 *     an action and return its handle at once; the caller polls status.
 *     Handle 0 means the whole body.
 *   - All calls come from one thread, except halt, which may be called from
 *     any thread at any time.
 *   - The adapter keeps every robot and manufacturer safety limit itself.
 *     Caps passed in can only lower those limits, never raise them.
 *
 * A shared library exports one function named RS_BODY_ENTRY that returns a
 * pointer to a table valid until the library is unloaded.
 *
 * Licence: Apache-2.0.
 */
#ifndef RS_BODY_H
#define RS_BODY_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define RS_BODY_ABI_VERSION 1
#define RS_BODY_ENTRY "rs_body_v1"

/* Result of every call. */
typedef int32_t rs_result;
#define RS_OK               0
#define RS_ERR_UNSUPPORTED  1  /* this body cannot do it (say without a speaker) */
#define RS_ERR_ARGUMENT     2  /* malformed argument */
#define RS_ERR_NOT_FOUND    3  /* object, part, hand or handle not known or not seen */
#define RS_ERR_BUSY         4  /* the effector is in use by another running action */
#define RS_ERR_FAULT        5  /* the body is in a fault or safety stop */

/* Three-valued answer of evaluate. Unknown always takes the cautious side. */
typedef int32_t rs_tri;
#define RS_FALSE    0
#define RS_TRUE     1
#define RS_UNKNOWN  2

/* State reported by status. For handle 0 it is the state of the body. */
typedef int32_t rs_state;
#define RS_RUNNING    0  /* action still running; body: some action running */
#define RS_SUCCEEDED  1  /* action finished as asked */
#define RS_FAILED     2  /* action stopped; see event and reason */
#define RS_IDLE       3  /* body only: ready, nothing running */
#define RS_HALTED     4  /* stopped by halt and now in a safe hold */
#define RS_FAULTED    5  /* body only: fault or safety stop, needs the owner */

/* Why an action failed, mapped by the plan engine to RS failure handling. */
typedef int32_t rs_event;
#define RS_EVENT_NONE         0
#define RS_EVENT_LIMIT        1  /* at a force or torque cap for 0.5 s with less than 2 mm or 2 deg progress */
#define RS_EVENT_SLIP         2  /* the held object moved relative to the hand */
#define RS_EVENT_ROBOT_LIMIT  3  /* the robot's own rated limit was reached before the cap */
#define RS_EVENT_LOST         4  /* the frame object could no longer be observed */
#define RS_EVENT_UNREACHABLE  5  /* the path cannot be followed by this body */
#define RS_EVENT_OTHER        6  /* see reason text */

typedef uint32_t rs_handle;

typedef struct rs_pose {
    double position[3];     /* m */
    double orientation[4];  /* unit quaternion w, x, y, z */
} rs_pose;

typedef struct rs_wrench {
    double force[3];   /* N */
    double torque[3];  /* Nm */
} rs_wrench;

/* One sample of a motion: the motion evaluator's output at 100 Hz. */
typedef struct rs_path_point {
    double t;               /* s from the start of the move */
    double position[3];     /* m, in the call's frame */
    double orientation[4];  /* w, x, y, z, in the call's frame */
    double grip;            /* gripper opening in m; negative leaves it unchanged */
} rs_path_point;

/* One sample of a force profile. */
typedef struct rs_wrench_point {
    double t;          /* s from the start */
    rs_wrench wrench;  /* in the call's frame */
} rs_wrench_point;

/* Caps for one action. Zero means no cap from the skill (robot limits still apply). */
typedef struct rs_caps {
    double force;   /* N, magnitude at the hand */
    double torque;  /* Nm, magnitude at the hand */
    double speed;   /* m/s, end-effector speed */
} rs_caps;

typedef struct rs_status_info {
    rs_state state;
    rs_event event;     /* set when state is RS_FAILED */
    double progress;    /* 0 to 1, fraction of the action done */
    char reason[64];    /* optional UTF-8 detail, NUL-terminated */
} rs_status_info;

/*
 * Effector names: "left" and "right" (hands), "base" (the whole body, for
 * walk and convey) and "head" (cameras, for look-at). A body that lacks one
 * returns RS_ERR_NOT_FOUND.
 */
typedef struct rs_body {
    uint32_t abi_version;  /* RS_BODY_ABI_VERSION */
    uint32_t reserved;     /* 0 */
    void *context;         /* passed back as the first argument of every call */

    /* 1. Where an object, part or effector is now, in the world frame. */
    rs_result (*locate)(void *context, const char *ref, rs_pose *pose);

    /* 2. Answer a registry predicate, such as "upright" with args {"bottle"}. */
    rs_result (*evaluate)(void *context, const char *predicate,
                          const char *const *args, int32_t arg_count, rs_tri *answer);

    /* 3. Follow a path with one effector. */
    rs_result (*move)(void *context, const char *effector, const char *frame,
                      const rs_path_point *points, int32_t count,
                      const rs_caps *caps, rs_handle *action);

    /* 4. Close a hand on an object or part. */
    rs_result (*grasp)(void *context, const char *hand, const char *ref,
                       const rs_caps *caps, rs_handle *action);

    /* 5. Open a hand. */
    rs_result (*release)(void *context, const char *hand, rs_handle *action);

    /* 6. Press or twist with a hand, following a wrench profile. */
    rs_result (*apply)(void *context, const char *hand, const char *frame,
                       const rs_wrench_point *points, int32_t count,
                       const rs_caps *caps, rs_handle *action);

    /* 7. The wrench measured at a hand now, in the world frame. */
    rs_result (*read_wrench)(void *context, const char *hand, rs_wrench *wrench);

    /* 8. Speak a sentence. */
    rs_result (*say)(void *context, const char *text, rs_handle *action);

    /* 9. Stop an action (0: every action) and come to a safe hold. */
    rs_result (*halt)(void *context, rs_handle action);

    /* 10. State of an action, or of the body for handle 0. */
    rs_result (*status)(void *context, rs_handle action, rs_status_info *info);
} rs_body;

/* The exported entry point: const rs_body *rs_body_v1(void); */
typedef const rs_body *(*rs_body_entry_fn)(void);

#ifdef __cplusplus
}
#endif

#endif /* RS_BODY_H */
