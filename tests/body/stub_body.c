/*
 * A minimal body adapter used by tests/test_match.py. It knows one object,
 * "bottle", answers upright(bottle) with true and everything else with
 * unknown, and finishes every action at once. It also exports
 * rs_layout_sizes so the tests can compare the C layout with ctypes and
 * Delphi.
 */
#include <stddef.h>
#include <string.h>
#include "rs_body.h"

static rs_handle next_handle = 0;
static char last_text[64];

static rs_result locate(void *context, const char *ref, rs_pose *pose) {
    (void)context;
    if (strcmp(ref, "bottle") != 0 && strcmp(ref, "left") != 0 && strcmp(ref, "right") != 0)
        return RS_ERR_NOT_FOUND;
    memset(pose, 0, sizeof *pose);
    pose->position[0] = strcmp(ref, "bottle") == 0 ? 0.5 : 0.0;
    pose->orientation[0] = 1.0;
    return RS_OK;
}

static rs_result evaluate(void *context, const char *predicate, const char *const *args,
                          int32_t arg_count, rs_tri *answer) {
    (void)context;
    *answer = (strcmp(predicate, "upright") == 0 && arg_count == 1 && strcmp(args[0], "bottle") == 0)
        ? RS_TRUE : RS_UNKNOWN;
    return RS_OK;
}

static rs_result start(rs_handle *action) {
    *action = ++next_handle;
    return RS_OK;
}

static rs_result move(void *context, const char *effector, const char *frame,
                      const rs_path_point *points, int32_t count, const rs_caps *caps, rs_handle *action) {
    (void)context; (void)frame; (void)caps;
    if (strcmp(effector, "left") != 0 && strcmp(effector, "right") != 0) return RS_ERR_NOT_FOUND;
    if (count < 1 || points[count - 1].t < 0) return RS_ERR_ARGUMENT;
    return start(action);
}

static rs_result grasp(void *context, const char *hand, const char *ref, const rs_caps *caps, rs_handle *action) {
    (void)context; (void)hand; (void)ref;
    if (caps->force < 0) return RS_ERR_ARGUMENT;
    return start(action);
}

static rs_result release(void *context, const char *hand, rs_handle *action) {
    (void)context; (void)hand;
    return start(action);
}

static rs_result apply(void *context, const char *hand, const char *frame,
                       const rs_wrench_point *points, int32_t count, const rs_caps *caps, rs_handle *action) {
    (void)context; (void)hand; (void)frame; (void)points; (void)count; (void)caps;
    return start(action);
}

static rs_result read_wrench(void *context, const char *hand, rs_wrench *wrench) {
    (void)context;
    if (strcmp(hand, "left") != 0) return RS_ERR_NOT_FOUND;
    memset(wrench, 0, sizeof *wrench);
    wrench->force[2] = -3.0;
    return RS_OK;
}

static rs_result say(void *context, const char *text, rs_handle *action) {
    (void)context;
    strncpy(last_text, text, sizeof last_text - 1);
    return start(action);
}

static rs_result halt(void *context, rs_handle action) {
    (void)context; (void)action;
    return RS_OK;
}

static rs_result status(void *context, rs_handle action, rs_status_info *info) {
    (void)context;
    memset(info, 0, sizeof *info);
    if (action == 0) { info->state = RS_IDLE; return RS_OK; }
    if (action > next_handle) return RS_ERR_NOT_FOUND;
    info->state = RS_SUCCEEDED;
    info->progress = 1.0;
    strncpy(info->reason, last_text, sizeof info->reason - 1);
    return RS_OK;
}

static const rs_body table = {
    RS_BODY_ABI_VERSION, 0, NULL,
    locate, evaluate, move, grasp, release, apply, read_wrench, say, halt, status,
};

const rs_body *rs_body_v1(void) { return &table; }

/* Sizes and offsets for the layout tests, in a fixed order. */
const size_t rs_layout_sizes[] = {
    sizeof(rs_pose), sizeof(rs_wrench), sizeof(rs_path_point), sizeof(rs_wrench_point),
    sizeof(rs_caps), sizeof(rs_status_info), sizeof(rs_body),
    offsetof(rs_status_info, progress), offsetof(rs_status_info, reason),
    offsetof(rs_body, context), offsetof(rs_body, locate), offsetof(rs_body, status),
};
