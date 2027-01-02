"""Unit tests for EventScript AST mutations, transactions, jump resolution &
direction flipping, cloning, links, object-ref shifting, and string helpers."""
from __future__ import annotations

import pytest

from eventast import (
    CommandNode,
    CompileError,
    ConditionalNode,
    DanglingJumpError,
    DanglingLinkError,
    EmptyFunctionError,
    EmptyPointerStrategy,
    EmptySlot,
    EventScript,
    FunctionEndTarget,
    FunctionEntryTarget,
    FunctionLink,
    GotoNode,
    JumpRangeError,
    MAX_CONDITIONAL_BODY_BYTES,
    MAX_PC_OBJECTS,
    MAX_SNES_OBJECTS,
    MidInstructionTarget,
    NodeId,
    NodeTarget,
    OBJ_REF_OPCODES,
    ObjectLimitError,
    OwnedFunction,
    PacketSizeError,
    RawConditionalNode,
    RawRelativeTarget,
    ScriptEndTarget,
    ScriptObject,
    StatementEntryTarget,
    parse_event_script,
    parse_flux_file,
    script_digest,
)
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand as EC, FuncSync, Operation, Platform

_PAUSE_QUARTER = EC.generic_zero_arg(0xB9)  # 1-byte filler


def _make_script(
    *obj_startup_cmds: list[EC],
    platform: Platform = Platform.SNES,
) -> EventScript:
    """Build an EventScript with one object per argument (Startup slot 0)."""
    script = EventScript(platform=platform)
    for cmds in obj_startup_cmds:
        script.append_object(cmds)
    return script


# --------------------------------------------------------------------------- #
# Transactions, Jump Limits, and Atomicity                                    #
# --------------------------------------------------------------------------- #

class TestTransactionsAndLimits:
    def test_jump_overflow_in_transaction_raises_valueerror_and_rolls_back(self):
        """An edit pushing a 1-byte jump past 255 must raise JumpRangeError
        (subclass of ValueError) and leave AST + bytes completely unchanged."""
        script = EventScript()
        script.append_object([])
        f0 = script.get_owned_function(0, 0)

        ret_node = script.make_statement(EC.return_cmd())
        # Outer Goto jumps 250 bytes (fits even after +3), inner If has 253B body (254 -> 257 overflows!)
        inner_if = ConditionalNode(
            node_id=script.allocate_node_id(),
            condition=EC.if_has_item(2, 1),
            body=[script.make_statement(_PAUSE_QUARTER) for _ in range(253)],
        )
        # Outer Goto targets the 247th pause inside inner_if (2B goto + 3B if + 246B - 1 = 250; +3 -> 253 fits)
        outer_goto = GotoNode(
            node_id=script.allocate_node_id(),
            target=NodeTarget(inner_if.body[246].node_id),
        )
        script.insert_statements(f0, 0, [outer_goto, inner_if, ret_node])
        before_bytes = bytes(script.to_packet_bytes())

        with pytest.raises(JumpRangeError) as exc_info:
            with script.transaction():
                script.insert_statements(
                    inner_if, 0, [script.make_statement(_PAUSE_QUARTER) for _ in range(3)]
                )

        assert isinstance(exc_info.value, ValueError)
        assert exc_info.value.node_id == inner_if.node_id
        assert bytes(script.to_packet_bytes()) == before_bytes
        assert len(script.get_owned_function(0, 0).body[1].body) == 253

    def test_conditional_body_limit_254_ok_255_fails(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        cond = ConditionalNode(
            node_id=script.allocate_node_id(),
            condition=EC.if_has_item(1, 1),
            body=[script.make_statement(_PAUSE_QUARTER) for _ in range(MAX_CONDITIONAL_BODY_BYTES)],
        )
        script.insert_statements(f0, 0, [cond, script.make_statement(EC.return_cmd())])
        assert script.materialize_command(cond).args[-1] == 255

        with pytest.raises(JumpRangeError):
            with script.transaction():
                script.insert_command(cond, 0, _PAUSE_QUARTER)
        assert len(script.get_owned_function(0, 0).body[0].body) == MAX_CONDITIONAL_BODY_BYTES

    def test_transaction_rollback_restores_mutated_mem_copy_payload(self):
        """Transaction snapshots must deep-copy mutable bytearray payloads (e.g. 0x4E)."""
        mc = EC.mem_copy(0x7E2600, bytearray([0x11, 0x22, 0x33]))
        script = _make_script([mc, EC.return_cmd()])
        mc_node = script.get_owned_function(0, 0).body[0]

        with pytest.raises(RuntimeError):
            with script.transaction():
                script.patch_mem_copy_bytes(mc_node.node_id, 1, bytes([0xFF]))
                raise RuntimeError("abort")

        restored_node = script.get_owned_function(0, 0).body[0]
        assert restored_node.command.args[-1] == bytearray([0x11, 0x22, 0x33])

    def test_transaction_rollback_restores_strings_and_modified_strings(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        cond = ConditionalNode(
            script.allocate_node_id(),
            EC.if_has_item(1, 1),
            [script.make_statement(_PAUSE_QUARTER) for _ in range(MAX_CONDITIONAL_BODY_BYTES)],
        )
        script.insert_statements(f0, 0, [cond, script.make_statement(EC.return_cmd())])
        assert script.strings == []
        assert script.modified_strings is False

        with pytest.raises(JumpRangeError):
            with script.transaction():
                idx = script.add_py_string("Hi{null}")
                script.insert_command(cond, 0, EC.auto_text_box(idx))

        assert script.strings == []
        assert script.modified_strings is False

    def test_init_with_existing_objects_seeds_id_counters_and_rejects_duplicates(self):
        original = _make_script([EC.return_cmd()])
        wrapped = EventScript(objects=original.objects)
        wrapped.append_object([EC.pause(1)])
        uids = [o.uid for o in wrapped.objects]
        nids = [s.node_id for s in wrapped.iter_statements()]
        assert len(set(uids)) == len(uids) == 2
        assert len(set(nids)) == len(nids) == 2

        # Manually introducing duplicate NodeId raises CompileError on compile
        f0 = wrapped.get_owned_function(0, 0)
        f0.body.append(CommandNode(node_id=f0.body[0].node_id, command=EC.pause(1)))
        with pytest.raises(CompileError):
            wrapped.compile()

    def test_mutating_corrupt_raw_passthrough_script_raises(self):
        corrupt = parse_event_script(bytes([0x01, 0x64]))
        assert corrupt.is_corrupt
        with pytest.raises(ValueError, match="corrupt"):
            corrupt.append_object()
        with pytest.raises(ValueError, match="corrupt"):
            corrupt.set_string_index(0xD80000)

    def test_snes_object_limit_enforced_pc_allows_up_to_128(self):
        snes = EventScript(platform=Platform.SNES)
        for _ in range(MAX_SNES_OBJECTS):
            snes.append_object()
        with pytest.raises(ObjectLimitError):
            snes.append_object()

        pc = EventScript(platform=Platform.PC)
        for _ in range(MAX_PC_OBJECTS):
            pc.append_object()
        assert pc.num_objects == MAX_PC_OBJECTS
        assert pc.compile().num_objects == MAX_PC_OBJECTS
        with pytest.raises(ObjectLimitError):
            pc.append_object()

        # Compiler also enforces the 128-object PC cap directly
        pc.objects.append(pc._clone_script_object(pc.objects[0]))
        with pytest.raises(ObjectLimitError):
            pc.compile()

    def test_packet_size_error_above_16bit_ceiling(self):
        script = EventScript(platform=Platform.PC)
        # 64KB+ via a few large 0x4E Mem Copy blocks exceeds 0xFFFF script_end
        big_copy = EC.mem_copy(0x7E2600, bytearray(0x4000))
        script.append_object([big_copy, big_copy, big_copy, big_copy, EC.return_cmd()])
        with pytest.raises(PacketSizeError):
            script.compile()

    def test_invalid_raw_relative_goto_opcode_and_materialize_command_isolation(self):
        script = _make_script([EC.script_speed(3), EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        # Mutating the EventCommand returned by materialize_command must not alter the AST
        mat = script.materialize_command(f0.body[0])
        mat.args[0] = 99
        assert f0.body[0].command.args[0] == 3

        f0.body.insert(0, GotoNode(script.allocate_node_id(), RawRelativeTarget(0x99, 1)))
        with pytest.raises(CompileError):
            script.compile()

    def test_mid_instruction_target_out_of_bounds_raises_compile_error(self):
        script = _make_script([EC.pause(1), EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        pause_node = f0.body[0]  # 1-byte command: no valid mid-instruction offset exists
        f0.body.insert(0, GotoNode(script.allocate_node_id(), MidInstructionTarget(pause_node.node_id, 1)))
        with pytest.raises(CompileError):
            script.compile()

    def test_edits_never_create_mid_instruction_targets_and_warn(self):
        script = _make_script([EC.change_location(1, 2, 3), EC.pause(1), EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        n0 = f0.body[0]  # 5-byte command at 0x20..0x25

        # resolve_address_to_target snaps mid-instruction address to command start and warns
        with pytest.warns(UserWarning, match="mid-instruction"):
            resolved = script.resolve_address_to_target(0x22)
        assert resolved == NodeTarget(n0.node_id)

        # make_statement / insert_command snap explicit MidInstructionTarget and warn
        with pytest.warns(UserWarning, match="MidInstructionTarget"):
            stmt = script.make_statement(
                EC.jump_forward(1), target=MidInstructionTarget(n0.node_id, 2)
            )
        assert isinstance(stmt, GotoNode)
        assert stmt.target == NodeTarget(n0.node_id)

        # replace_statement replacing a 5B command with jump_forward(1) snaps to start and warns
        with pytest.warns(UserWarning, match="mid-instruction"):
            replaced = script.replace_statement(n0.node_id, EC.jump_forward(1))
        assert isinstance(replaced, GotoNode)
        assert replaced.target == NodeTarget(n0.node_id)
        script.compile()

    def test_preexisting_mid_instruction_target_preserved_until_touched(self):
        # 0x20: 10 04 -> 0x25 (byte +1 inside 77 17 at 0x24)
        # 0x22: 71 17 (2B)
        # 0x24: 77 17 (2B)
        # 0x26: 00 Return (1B)
        body = (
            EC.jump_forward(4).to_bytearray()
            + EC.generic_one_arg(0x71, 23).to_bytearray()
            + EC.generic_one_arg(0x77, 23).to_bytearray()
            + EC.return_cmd().to_bytearray()
        )
        raw = bytearray([1]) + b"".join(int.to_bytes(0x20, 2, "little") for _ in range(16)) + body
        script = parse_event_script(raw)
        f0 = script.get_owned_function(0, 0)
        goto_node = f0.body[0]
        target_node = f0.body[2]
        assert goto_node.target == MidInstructionTarget(target_node.node_id, 1)

        # Editing an unrelated node preserves the preexisting MidInstructionTarget without warning
        script.insert_command(f0, 1, EC.pause(1))
        assert goto_node.target == MidInstructionTarget(target_node.node_id, 1)

        # Touching target_node via replace_statement snaps the jump to its start and warns
        with pytest.warns(UserWarning, match="snapped jump to start"):
            script.replace_statement(target_node.node_id, EC.pause(1))
        assert goto_node.target == NodeTarget(target_node.node_id)
        script.compile()

    def test_empty_owned_function_raises_empty_function_error_and_rolls_back(self):
        script = _make_script([EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        only_id = f0.body[0].node_id

        # Deleting the last statement in a transaction rolls back with EmptyFunctionError
        with pytest.raises(EmptyFunctionError) as exc_info:
            with script.transaction():
                script.delete_nodes([only_id])
        assert isinstance(exc_info.value, CompileError)
        assert exc_info.value.obj_index == 0
        assert exc_info.value.func_id == 0
        assert len(script.get_owned_function(0, 0).body) == 1

        # Deleting all statements and refilling inside the same transaction succeeds
        with script.transaction():
            f0_live = script.get_owned_function(0, 0)
            script.delete_nodes([f0_live.body[0].node_id])
            script.insert_command(f0_live, 0, EC.end_cmd())
        assert [s.command for s in script.get_owned_function(0, 0).body] == [EC.end_cmd()]

        # Non-Startup empty OwnedFunction also fails compilation with exact coordinates
        f1 = script.init_function(0, 1)
        script.delete_nodes([f1.body[0].node_id])
        with pytest.raises(EmptyFunctionError) as exc_info2:
            script.compile()
        assert (exc_info2.value.obj_index, exc_info2.value.func_id) == (0, 1)

        # An OwnedFunction carrying trailing_raw bytes is non-empty and compiles cleanly
        f1.trailing_raw = b"\x00"
        script.compile()

    def test_snes_0x6e_is_plain_command_and_does_not_crash(self):
        snes_0x6e = EC.generic_zero_arg(0x6E)
        script = _make_script([snes_0x6e, _PAUSE_QUARTER, EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        assert isinstance(f0.body[0], CommandNode)
        with script.transaction():
            script.insert_command(f0, 1, _PAUSE_QUARTER)
        assert [script.materialize_command(s) for s in f0.body] == [
            snes_0x6e, _PAUSE_QUARTER, _PAUSE_QUARTER, EC.return_cmd()
        ]


# --------------------------------------------------------------------------- #
# Conditionals, Updates, and Boundary Clarity                                 #
# --------------------------------------------------------------------------- #

class TestConditionalsAndUpdates:
    def test_three_level_nested_conditional_insert_update_delete(self):
        leaf = EC.pause(1)
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)

        leaf_node = script.make_statement(leaf)
        if3 = ConditionalNode(script.allocate_node_id(), EC.if_storyline_counter_lt(3, 0), [leaf_node])
        if2 = ConditionalNode(script.allocate_node_id(), EC.if_storyline_counter_lt(2, 0), [if3])
        if1 = ConditionalNode(script.allocate_node_id(), EC.if_storyline_counter_lt(1, 0), [if2])
        script.insert_statements(f0, 0, [if1, script.make_statement(EC.return_cmd())])

        def _jumps():
            return tuple(script.materialize_command(n).args[-1] for n in (if1, if2, if3))

        assert _jumps() == (8, 5, 2)

        # Insert 2B command at end of innermost conditional (zero ambiguity!)
        added = script.insert_command(if3, 1, EC.script_speed(5))
        assert _jumps() == (10, 7, 4)

        # Resize leaf 1B -> 2B
        script.replace_statement(leaf_node.node_id, EC.script_speed(9))
        assert _jumps() == (11, 8, 5)

        # Delete second child
        script.delete_nodes([added.node_id])
        assert _jumps() == (9, 6, 3)

    def test_update_command_preserves_forward_and_backward_gotos_across_resizes(self):
        """Updating a node targeted by both forward (0x10) and backward (0x11) Gotos
        must keep both Gotos locked onto that node across same-size, growing, and shrinking edits."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)

        c0 = script.make_statement(EC.script_speed(1))
        c1 = script.make_statement(EC.pause(1))
        fwd_goto = GotoNode(script.allocate_node_id(), NodeTarget(c0.node_id))
        bwd_goto = GotoNode(script.allocate_node_id(), NodeTarget(c0.node_id))
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [fwd_goto, c0, c1, bwd_goto, ret])

        for replacement in (
            EC.script_speed(2),              # 2B -> 2B
            EC.generic_two_arg(0x2C, 1, 2),  # 2B -> 3B
            EC.pause(1),                     # 3B -> 1B
        ):
            with script.transaction():
                script.replace_statement(c0.node_id, replacement)
            lay = script.layout()
            c0_addr = lay.node_offset[c0.node_id]

            fwd_cmd = script.materialize_command(fwd_goto)
            assert fwd_cmd.command == 0x10
            assert lay.node_offset[fwd_goto.node_id] + 1 + fwd_cmd.args[0] == c0_addr

            bwd_cmd = script.materialize_command(bwd_goto)
            assert bwd_cmd.command == 0x11
            assert lay.node_offset[bwd_goto.node_id] + 1 - bwd_cmd.args[0] == c0_addr

    def test_update_conditional_preserves_body_and_unwrapping_promotes_body(self):
        body_cmd = EC.script_speed(1)
        ret = EC.return_cmd()
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)

        child = script.make_statement(body_cmd)
        cond = ConditionalNode(
            script.allocate_node_id(),
            EC.if_mem_op_value(0x7F0200, Operation.EQUALS, 1, 1, 0),
            [child],
        )
        script.insert_statements(f0, 0, [cond, script.make_statement(ret)])

        # Resize conditional opcode 1B (0x12, 5B) -> 2B (0x13, 6B)
        updated_if = EC.if_mem_op_value(0x7F0200, Operation.EQUALS, 2, 2, 0)
        script.replace_statement(cond.node_id, updated_if)
        assert isinstance(f0.body[0], ConditionalNode)
        assert f0.body[0].body == [child]
        assert script.materialize_command(f0.body[0]).args[-1] == len(body_cmd) + 1

        # Convert ConditionalNode -> CommandNode: child is promoted immediately after it!
        script.replace_statement(cond.node_id, EC.pause(1))
        assert len(f0.body) == 3
        assert isinstance(f0.body[0], CommandNode) and f0.body[0].command == EC.pause(1)
        assert f0.body[1] is child
        assert f0.body[2].command == ret

    def test_convert_command_to_conditional_creates_empty_jump_one(self):
        script = _make_script([EC.pause(1), EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        first_id = f0.body[0].node_id

        new_stmt = script.replace_statement(first_id, EC.if_storyline_counter_lt(0x10, 0))
        assert isinstance(new_stmt, ConditionalNode)
        assert new_stmt.node_id == first_id
        assert new_stmt.body == []
        assert script.materialize_command(new_stmt) == EC.if_storyline_counter_lt(0x10, 1)
        assert len(f0.body) == 2

    def test_replace_command_with_goto_resolves_implicit_offset_to_node_target(self):
        script = _make_script([EC.pause(1), EC.script_speed(1), EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        n0, n1, n2 = f0.body

        # Replacing n0 (@0x20, 1B) with jump_forward(3): pre-edit target = 0x20 + 1 + 3 = 0x24?
        # Wait: pre-edit n0=0x20 (1B), n1=0x21 (2B), n2=0x23 (1B).
        # Target 0x23 = 0x20 + 1 + 2 => jump_forward(2) targets n2!
        goto_stmt = script.replace_statement(n0.node_id, EC.jump_forward(2))
        assert isinstance(goto_stmt, GotoNode)
        assert goto_stmt.target == NodeTarget(n2.node_id)
        # After replacement, Goto is 2B (@0x20..0x22), n1 is @0x22..0x24, n2 is @0x24 -> compiled arg is 3!
        assert script.materialize_command(goto_stmt) == EC.jump_forward(3)

    def test_insert_at_end_of_func0_never_bleeds_into_func1(self):
        script = _make_script([EC.pause(1)])
        f1 = script.init_function(0, 1)
        f1_cmd = EC.script_speed(9)
        script.insert_command(f1, 0, f1_cmd)

        f0 = script.get_owned_function(0, 0)
        script.insert_command(f0, len(f0.body), EC.end_cmd())

        assert [s.command for s in script.get_owned_function(0, 0).body] == [EC.pause(1), EC.end_cmd()]
        assert [s.command for s in script.get_owned_function(0, 1).body] == [f1_cmd, EC.return_cmd()]
        # Round-trip re-parse must agree!
        reparsed = parse_event_script(script.to_packet_bytes())
        assert [s.command for s in reparsed.get_owned_function(0, 0).body] == [EC.pause(1), EC.end_cmd()]
        assert [s.command for s in reparsed.get_owned_function(0, 1).body] == [f1_cmd, EC.return_cmd()]


# --------------------------------------------------------------------------- #
# Deletion & Retargeting                                                      #
# --------------------------------------------------------------------------- #

class TestDeletionAndRetargeting:
    def test_delete_loop_start_retargets_backward_jump_to_next_command(self):
        """[c1, c2, loop->c1, ret] deleting c1 yields [c2, loop->c2, ret] (jump_back(3))."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        c1 = script.make_statement(EC.script_speed(1))
        c2 = script.make_statement(EC.script_speed(2))
        loop = GotoNode(script.allocate_node_id(), NodeTarget(c1.node_id), original_opcode=0x11)
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [c1, c2, loop, ret])
        assert script.materialize_command(loop) == EC.jump_back(5)

        with script.transaction():
            script.delete_nodes([c1.node_id])

        assert loop.target == NodeTarget(c2.node_id)
        assert [script.materialize_command(s) for s in f0.body] == [c2.command, EC.jump_back(3), ret.command]

    def test_delete_backward_jump_together_with_its_target(self):
        """[p1, p2, loop->p2, ret] deleting p2 and loop yields [p1, ret] cleanly."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        p1 = script.make_statement(EC.pause(1))
        p2 = script.make_statement(EC.pause(1))
        loop = GotoNode(script.allocate_node_id(), NodeTarget(p2.node_id), original_opcode=0x11)
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [p1, p2, loop, ret])

        with script.transaction():
            script.delete_nodes([p2.node_id, loop.node_id])

        assert [script.materialize_command(s) for s in f0.body] == [p1.command, ret.command]

    def test_straddling_multi_delete_shrinks_conditional_to_empty(self):
        """Deleting c_in (inside If) + c_out (after If) leaves If empty (jump=1)."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        c_in = script.make_statement(EC.script_speed(1))
        cond = ConditionalNode(script.allocate_node_id(), EC.if_has_item(1, 0), [c_in])
        c_out = script.make_statement(EC.script_speed(2))
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [cond, c_out, ret])

        with script.transaction():
            script.delete_nodes([c_in.node_id, c_out.node_id])

        assert cond.body == []
        assert script.materialize_command(cond) == EC.if_has_item(1, 1)
        assert [s.node_id for s in f0.body] == [cond.node_id, ret.node_id]

    def test_delete_target_of_mid_function_link_retargets_or_clears(self):
        script = _make_script([EC.end_cmd(), EC.pause(1), EC.return_cmd()], [EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        pause_node = f0.body[1]
        ret_node = f0.body[2]
        script.objects[1].slots[2] = FunctionLink(StatementEntryTarget(pause_node.node_id))

        # Deleting pause_node retargets mid-function link to ret_node (still in Obj 0 Func 0)
        script.delete_nodes([pause_node.node_id])
        assert script.get_slot(1, 2) == FunctionLink(StatementEntryTarget(ret_node.node_id))

        # Deleting ret_node (last remaining stmt in Obj 0 Func 0 after end) -> no next stmt in Obj 0 Func 0 -> STARTUP
        script.delete_nodes([ret_node.node_id])
        assert script.get_slot(1, 2) == EmptySlot(EmptyPointerStrategy.STARTUP)

    def test_delete_last_statement_retargets_goto_to_script_end(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        ret = script.make_statement(EC.return_cmd())
        goto = GotoNode(script.allocate_node_id(), NodeTarget(ret.node_id))
        script.insert_statements(f0, 0, [goto, ret])

        script.delete_nodes([ret.node_id])
        assert goto.target == ScriptEndTarget()
        assert script.materialize_command(goto) == EC.jump_forward(1)


# --------------------------------------------------------------------------- #
# Move / Drag-Drop, Automatic Goto Direction Flipping, and Cloning            #
# --------------------------------------------------------------------------- #

class TestMoveDirectionFlipAndClone:
    def test_goto_automatically_flips_forward_to_backward_and_back(self):
        """Moving a Goto's target across the Goto automatically flips 0x10 <-> 0x11."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        target_node = script.make_statement(EC.script_speed(5))  # 2B
        spacer = script.make_statement(EC.pause(1))              # 1B
        goto_node = GotoNode(script.allocate_node_id(), NodeTarget(target_node.node_id))
        ret = script.make_statement(EC.return_cmd())
        # Initial order: [goto@0x20 (2B), spacer@0x22 (1B), target@0x23 (2B), ret@0x25]
        script.insert_statements(f0, 0, [goto_node, spacer, target_node, ret])
        assert script.materialize_command(goto_node) == EC.jump_forward(2)  # 0x20+1+2 == 0x23

        # Move target BEFORE goto: [target@0x20 (2B), goto@0x22 (2B), spacer@0x24 (1B), ret@0x25]
        with script.transaction():
            script.move_nodes([target_node.node_id], f0, 0)
        assert script.materialize_command(goto_node) == EC.jump_back(3)  # 0x22+1-3 == 0x20

        # Move target BACK AFTER spacer: [goto@0x20 (2B), spacer@0x22 (1B), target@0x23 (2B), ret@0x25]
        with script.transaction():
            script.move_nodes([target_node.node_id], f0, 3)
        assert script.materialize_command(goto_node) == EC.jump_forward(2)

    def test_move_goto_target_beyond_255_bytes_raises_and_rolls_back(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        target_node = script.make_statement(EC.pause(1))
        goto_node = GotoNode(script.allocate_node_id(), NodeTarget(target_node.node_id))
        fillers = [script.make_statement(_PAUSE_QUARTER) for _ in range(260)]
        script.insert_statements(f0, 0, [goto_node, target_node, *fillers])
        before = bytes(script.to_packet_bytes())

        with pytest.raises(JumpRangeError):
            with script.transaction():
                script.move_nodes([target_node.node_id], f0, len(f0.body))

        assert bytes(script.to_packet_bytes()) == before

    def test_move_nested_selection_deduplicates_and_rejects_self_cycle(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        leaf = script.make_statement(EC.script_speed(1))
        inner = ConditionalNode(script.allocate_node_id(), EC.if_storyline_counter_lt(5, 0), [leaf])
        outer = ConditionalNode(script.allocate_node_id(), EC.if_has_item(1, 0), [inner])
        survivor = script.make_statement(EC.script_speed(9))
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [outer, survivor, ret])

        # Cannot drop outer inside its own descendant inner
        with pytest.raises(ValueError):
            script.move_nodes([outer.node_id], inner, 0)

        # Negative or out-of-range dest_index is rejected
        with pytest.raises(IndexError):
            script.move_nodes([survivor.node_id], f0, -1)
        with pytest.raises(IndexError):
            script.move_nodes([survivor.node_id], f0, len(f0.body) + 1)

        # Selecting [outer, leaf] moves outer once after survivor without duplicating leaf
        with script.transaction():
            script.move_nodes([outer.node_id, leaf.node_id], f0, 2)

        assert [s.node_id for s in f0.body] == [survivor.node_id, outer.node_id, ret.node_id]
        assert outer.body == [inner] and inner.body == [leaf]

    def test_clone_remaps_internal_loop_and_preserves_external_target(self):
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        ext_target = script.make_statement(EC.return_cmd())
        c1 = script.make_statement(EC.script_speed(1))
        mc = script.make_statement(EC.mem_copy(0x7E2600, bytearray([0xAA, 0xBB])))
        loop_internal = GotoNode(script.allocate_node_id(), NodeTarget(c1.node_id), original_opcode=0x11)
        jump_external = GotoNode(script.allocate_node_id(), NodeTarget(ext_target.node_id))
        script.insert_statements(f0, 0, [c1, mc, loop_internal, jump_external, ext_target])

        cloned = script.clone_statements([jump_external.node_id, c1.node_id, mc.node_id, loop_internal.node_id])
        assert len(cloned) == 4
        # Preserves execution order [c1', mc', loop', jump_ext']
        c1_copy, mc_copy, loop_copy, jump_ext_copy = cloned
        assert c1_copy.node_id != c1.node_id
        assert loop_copy.target == NodeTarget(c1_copy.node_id)
        assert jump_ext_copy.target == NodeTarget(ext_target.node_id)

        # Mutating cloned Mem Copy payload must not affect original
        mc_copy.command.args[-1][0] = 0x00
        assert mc.command.args[-1][0] == 0xAA

        # Inserting clone near ext_target compiles cleanly
        with script.transaction():
            script.insert_statements(f0, 4, cloned)
        assert script.materialize_command(loop_copy).command == 0x11

        # Pasting an external Goto > 255 bytes away raises JumpRangeError
        far_cloned = script.clone_statements([jump_external.node_id])
        script.append_object([_PAUSE_QUARTER] * 260 + [EC.return_cmd()])
        f_far = script.get_owned_function(1, 0)
        with pytest.raises(JumpRangeError):
            with script.transaction():
                script.insert_statements(f_far, len(f_far.body), far_cloned)


# --------------------------------------------------------------------------- #
# Objects, Functions, Links, and All 21 _OBJ_REF_CMDS                         #
# --------------------------------------------------------------------------- #

class TestObjectsFunctionsAndLinks:
    def test_delete_object_shifts_all_21_obj_ref_opcodes_including_conditionals(self):
        """Deleting Obj 1 must remove Call(Obj 1), reset dangling links, keep
        surviving links intact, and decrement args[0] by 2 on ALL 21 OBJ_REF_OPCODES
        (including conditional opcodes 0x27 and 0x28!)."""
        ret = EC.return_cmd()
        script = _make_script([], [EC.script_speed(1), ret], [EC.script_speed(2), ret])
        f0 = script.get_owned_function(0, 0)

        # Add a call to Obj 1 (must be deleted)
        script.insert_command(f0, 0, EC.call_obj_function(1, 0, 1, FuncSync.CONT))
        # Add one statement per opcode in OBJ_REF_OPCODES referencing Obj 2 (arg0 = 4 -> must become 2)
        ref_nodes = []
        for opcode in sorted(OBJ_REF_OPCODES):
            cmd = EC.get_blank_command(opcode)
            cmd.args[0] = 2 * 2  # Obj 2
            stmt = script.insert_command(f0, len(f0.body), cmd)
            ref_nodes.append(stmt)
        script.insert_command(f0, len(f0.body), ret)

        # Link Obj 0 Activate -> Obj 1 Startup (dangling after delete -> resets to STARTUP)
        # Link Obj 0 Touch    -> Obj 2 Startup (survives -> follows old Obj 2, now Obj 1!)
        # Link Obj 1 Slot 15  -> Obj 0 Startup (slot 15 cross-link regression)
        script.set_function_link(0, 1, 1, 0)
        script.set_function_link(0, 2, 2, 0)
        script.set_function_link(1, 15, 0, 0)

        with script.transaction():
            script.delete_object(1)

        assert script.num_objects == 2
        lay = script.layout()
        # Dangling link reset to Obj 0 Startup
        assert script.get_slot(0, 1) == EmptySlot(EmptyPointerStrategy.STARTUP)
        assert lay.slot_ptr[(0, 1)] == lay.slot_ptr[(0, 0)]
        # Surviving link still resolves to old Obj 2 (now Obj 1) Startup
        assert script.resolve_slot_target(0, 2) == (1, 0)
        assert lay.slot_ptr[(0, 2)] == lay.slot_ptr[(1, 0)]

        # Call to deleted Obj 1 removed, and every single one of the 21 OBJ_REF_OPCODES decremented to Obj 1 (arg0 == 2)
        cmds_after = [s for s in script.get_owned_function(0, 0).body if not (isinstance(s, CommandNode) and s.command == ret)]
        assert len(cmds_after) == len(OBJ_REF_OPCODES)
        for stmt in cmds_after:
            raw_cmd = stmt.condition if isinstance(stmt, ConditionalNode) else stmt.command
            assert raw_cmd.args[0] == 2 * 1, f"Opcode 0x{raw_cmd.command:02X} was not decremented"

    def test_insert_copy_object_shifts_obj_refs_forward_and_clones_cleanly(self):
        ret = EC.return_cmd()
        script = _make_script(
            [EC.remove_object(1), EC.generic_command(0x27, 2 * 1, 1), ret],
            [EC.remove_object(2), EC.script_speed(5), ret],
            [ret],
        )
        with script.transaction():
            script.insert_copy_object(copy_idx=1, insert_idx=1)

        assert script.num_objects == 4
        f0 = script.get_owned_function(0, 0)
        assert f0.body[0].command.args[0] == 2 * 2
        assert isinstance(f0.body[1], ConditionalNode)
        assert f0.body[1].condition.args[0] == 2 * 2
        # Both the inserted clone (Obj 1) and the original copy source (now Obj 2)
        # must follow old Obj 2 -> new Obj 3 (arg0 == 6)
        assert script.get_owned_function(1, 0).body[0].command.args[0] == 2 * 3
        assert script.get_owned_function(2, 0).body[0].command.args[0] == 2 * 3

    def test_empty_slot0_auto_initializes_startup_and_compiler_rejects_invalid_state(self):
        """Initializing a non-Startup function on an object with EmptySlot at slot 0
        auto-initializes Startup with Return; manually leaving slot 0 EmptySlot while
        owning slot 1 is rejected by the compiler to prevent slot-swapping on round-trip."""
        script = _make_script([EC.return_cmd()])
        empty_obj = ScriptObject(
            uid=script.allocate_object_id(),
            slots=[EmptySlot(EmptyPointerStrategy.STARTUP) for _ in range(16)],
        )
        script.objects.append(empty_obj)
        script.mark_dirty()

        # init_function on slot 1 auto-initializes slot 0 with Return
        script.init_function(1, 1)
        assert isinstance(script.get_slot(1, 0), OwnedFunction)
        assert [s.command for s in script.get_owned_function(1, 0).body] == [EC.return_cmd()]
        raw = script.to_packet_bytes()
        reparsed = parse_event_script(raw)
        assert isinstance(reparsed.get_slot(1, 0), OwnedFunction)
        assert isinstance(reparsed.get_slot(1, 1), OwnedFunction)

        # Manually forcing EmptySlot at slot 0 alongside OwnedFunction at slot 1 fails compile
        script.objects[1].slots[0] = EmptySlot(EmptyPointerStrategy.STARTUP)
        with pytest.raises(CompileError, match="EmptySlot at Startup"):
            script.compile()

    def test_replace_statement_preserves_raw_conditional_node_and_target(self):
        """Editing a RawConditionalNode with another conditional updates the condition
        in place while preserving its RawConditionalNode type and jump target."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        mc = script.make_statement(EC.mem_copy(0x7E2600, bytearray(range(20))))
        raw_cond = RawConditionalNode(
            node_id=script.allocate_node_id(),
            condition=EC.if_mem_op_value(0x7F0021, Operation.EQUALS, 1, 1, 15),
            target=MidInstructionTarget(mc.node_id, 14),
        )
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [raw_cond, mc, ret])

        updated_cond = EC.if_mem_op_value(0x7F0021, Operation.EQUALS, 2, 1, 0)
        result = script.replace_statement(raw_cond.node_id, updated_cond)
        assert result is raw_cond
        assert isinstance(result, RawConditionalNode)
        assert result.condition.args[1] == 2
        assert result.target == MidInstructionTarget(mc.node_id, 14)
        assert script.materialize_command(result).args[-1] == 15

    def test_set_function_unwrapping_conditional_preserves_kept_child_targets(self):
        """Unwrapping a conditional via set_function must keep Gotos pointing to
        retained children intact and retarget Gotos pointing to removed nodes."""
        script = _make_script([])
        f0 = script.get_owned_function(0, 0)
        child_b = script.make_statement(EC.pause(1))
        cond = ConditionalNode(script.allocate_node_id(), EC.if_has_item(1, 0), [child_b])
        goto_b = GotoNode(script.allocate_node_id(), NodeTarget(child_b.node_id))
        goto_cond = GotoNode(script.allocate_node_id(), NodeTarget(cond.node_id))
        ret = script.make_statement(EC.return_cmd())
        script.insert_statements(f0, 0, [goto_b, goto_cond, cond, ret])

        script.set_function(0, 0, [goto_b, goto_cond, child_b, ret])
        assert goto_b.target == NodeTarget(child_b.node_id)
        assert goto_cond.target == NodeTarget(child_b.node_id)
        script.compile()

        # Replacing a function's body with brand-new statements retargets incoming jumps to new_body[0]
        f1 = script.init_function(0, 1)
        old_f1_node = f1.body[0]
        jump_to_f1 = GotoNode(script.allocate_node_id(), NodeTarget(old_f1_node.node_id))
        script.insert_statements(script.get_owned_function(0, 0), 0, [jump_to_f1])
        fresh_node = script.make_statement(EC.end_cmd())
        script.set_function(0, 1, [fresh_node])
        assert jump_to_f1.target == NodeTarget(fresh_node.node_id)
        script.compile()

    def test_insert_statements_bounds_and_shift_obj_refs_overflow_and_truncated_flux(self, tmp_path):
        script = _make_script([EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        with pytest.raises(IndexError):
            script.insert_statements(f0, -1, [script.make_statement(EC.pause(1))])
        with pytest.raises(IndexError):
            script.insert_statements(f0, len(f0.body) + 1, [script.make_statement(EC.pause(1))])

        # Shifting an existing high obj-ref operand >= 0xFE raises CompileError instead of OverflowError
        bad_ref = EC.remove_object(0x7F)  # args[0] = 0xFE
        script.insert_command(f0, 0, bad_ref)
        with pytest.raises(CompileError, match="overflow"):
            script.insert_copy_object(0, 0)

        # Truncated .flux files raise ValueError rather than raw IndexError
        trunc = tmp_path / "trunc.flux"
        trunc.write_bytes(b"\x00" * 10)
        with pytest.raises(ValueError, match="Truncated"):
            parse_flux_file(trunc)

    def test_resolve_slot_target_no_recursion_and_matches_compiler_for_linked_startup(self):
        script = _make_script([EC.return_cmd()], [EC.return_cmd()])
        # Point Obj 0 Startup at Obj 1 Startup, with Obj 0 slot 1 = PREV_REAL
        script.objects[0].slots[0] = FunctionLink(FunctionEntryTarget(script.objects[1].uid, 0))
        script.mark_dirty()
        assert script.resolve_slot_target(0, 1) == (1, 0)
        lay = script.layout()
        assert lay.slot_ptr[(0, 1)] == lay.slot_ptr[(1, 0)]

        # Deleting Obj 1 resets Obj 0 slot 0 to EmptySlot(STARTUP); must not infinitely recurse
        script.delete_object(1)
        assert script.resolve_slot_target(0, 0) is None
        assert script.resolve_slot_target(0, 1) is None

    def test_negative_and_out_of_range_indices_rejected(self):
        script = _make_script([EC.return_cmd()], [EC.return_cmd()])
        with pytest.raises(IndexError):
            script.delete_object(-1)
        with pytest.raises(IndexError):
            script.insert_copy_object(0, -1)
        with pytest.raises(IndexError):
            script.append_copy_object(-1)
        with pytest.raises(ValueError):
            script.set_function_link(0, -16, 1, 0)
        with pytest.raises(ValueError):
            script.break_function_link(0, -16)
        with pytest.raises(ValueError):
            script.set_function_link(0, 1, 0, -15)
        with pytest.raises(ValueError):
            script.remove_function(0, 16)
        with pytest.raises(ValueError):
            script.get_obj_strings(-1)

        empty = EventScript()
        with pytest.raises(ValueError):
            empty.get_obj_strings(0)

    def test_set_function_preserves_incoming_links_and_clears_when_emptied(self):
        script = _make_script([EC.return_cmd()], [EC.return_cmd()])
        f01 = script.init_function(0, 1)
        script.set_function_link(1, 1, 0, 1)

        # Replacing Obj 0 Func 1 with new statements keeps Obj 1 Func 1 linked to (0, 1)
        kept = f01.body[0]
        added = script.make_statement(EC.pause(1))
        script.set_function(0, 1, [added, kept])
        assert script.resolve_slot_target(1, 1) == (0, 1)
        assert script.get_owned_function(0, 1).body == [added, kept]

        # Emptying Obj 0 Func 1 turns it into EmptySlot and resets incoming links to STARTUP
        script.set_function(0, 1, [])
        assert isinstance(script.get_slot(0, 1), EmptySlot)
        assert script.get_slot(1, 1) == EmptySlot(EmptyPointerStrategy.STARTUP)

    def test_function_end_target_cloning_and_deletion_retargeting(self):
        script = _make_script([EC.pause(1), EC.return_cmd()], [EC.return_cmd()])
        obj0_uid = script.objects[0].uid
        f0 = script.get_owned_function(0, 0)
        f1 = script.init_function(0, 1)
        goto_end = GotoNode(script.allocate_node_id(), FunctionEndTarget(obj0_uid, 0))
        script.insert_statements(f0, 0, [goto_end])

        # Cloning Obj 0 remaps FunctionEndTarget to the cloned object's own uid
        copy_idx = script.append_copy_object(0)
        copy_uid = script.objects[copy_idx].uid
        copied_goto = script.get_owned_function(copy_idx, 0).body[0]
        assert isinstance(copied_goto, GotoNode)
        assert copied_goto.target == FunctionEndTarget(copy_uid, 0)

        # A jump in Obj 0 Func 0 targeting FunctionEndTarget(obj0, 1) retargets to next
        # surviving statement (Obj 1 Func 0) when Func 1 is removed — not ScriptEndTarget
        f0_end_f1 = GotoNode(script.allocate_node_id(), FunctionEndTarget(obj0_uid, 1))
        script.insert_statements(f0, 1, [f0_end_f1])
        obj1_first = script.get_owned_function(1, 0).body[0]
        script.set_function(0, 1, [])
        assert f0_end_f1.target == NodeTarget(obj1_first.node_id)
        assert f1 is not None

    def test_find_node_owner_patch_mem_copy_and_delete_object_keep_calls(self):
        mc = EC.mem_copy(0x7E2600, bytes([0x01, 0x02, 0x03]))
        call_obj1 = EC.call_obj_function(1, 0, 1, FuncSync.CONT)
        script = _make_script([call_obj1, mc, EC.return_cmd()], [EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        mc_node = f0.body[1]
        assert script.find_node_owner(mc_node.node_id) == (0, 0)

        script.patch_mem_copy_bytes(mc_node.node_id, 1, b"\xAA\xBB")
        assert mc_node.command.args[-1] == bytearray([0x01, 0xAA, 0xBB])
        with pytest.raises(ValueError):
            script.patch_mem_copy_bytes(mc_node.node_id, 2, b"\x00\x00")
        with pytest.raises(ValueError):
            script.patch_mem_copy_bytes(f0.body[0].node_id, 0, b"\x00")

        # delete_object(..., remove_calls=False) retains the call command
        script.delete_object(1, remove_calls=False)
        assert script.num_objects == 1
        assert script.get_owned_function(0, 0).body[0].command == call_obj1

    def test_function_lifecycle_append_init_remove_link_break(self):
        ret = EC.return_cmd()
        script = _make_script([EC.pause(1), ret], [EC.script_speed(2), ret])

        # Slot 1 starts empty (resolves to Startup)
        assert isinstance(script.get_slot(0, 1), EmptySlot)
        assert script.resolve_slot_target(0, 1) == (0, 0)

        # init_function makes slot 1 owned
        script.init_function(0, 1)
        assert isinstance(script.get_slot(0, 1), OwnedFunction)

        # append_function allocates slot 3, then slot 4
        assert script.append_function(0) == 3
        assert script.append_function(0) == 4
        script.insert_command(script.get_owned_function(0, 4), 0, EC.script_speed(9))

        # Removing slot 3 preserves slot 4 and allows slot 3 to be reused
        script.remove_function(0, 3)
        assert isinstance(script.get_slot(0, 3), EmptySlot)
        assert isinstance(script.get_slot(0, 4), OwnedFunction)
        assert script.get_owned_function(0, 4).body[0].command == EC.script_speed(9)
        assert script.append_function(0) == 3

        # Cross-object links (both backward and forward) never corrupt preceding functions
        script.set_function_link(1, 1, 0, 0)
        script.set_function_link(0, 1, 1, 0)
        assert script.resolve_slot_target(1, 1) == (0, 0)
        assert script.resolve_slot_target(0, 1) == (1, 0)
        assert [s.command for s in script.get_owned_function(0, 0).body] == [EC.pause(1), ret]
        assert [s.command for s in script.get_owned_function(1, 0).body] == [EC.script_speed(2), ret]

        # Break link reverts to EmptySlot(STARTUP)
        script.break_function_link(0, 1)
        assert script.get_slot(0, 1) == EmptySlot(EmptyPointerStrategy.STARTUP)

    def test_dangling_jump_and_link_errors_raised_on_compile(self):
        script = _make_script([EC.return_cmd()])
        f0 = script.get_owned_function(0, 0)
        f0.body.insert(0, GotoNode(script.allocate_node_id(), NodeTarget(NodeId(9999))))
        with pytest.raises(DanglingJumpError):
            script.compile()

        script2 = _make_script([EC.return_cmd()])
        script2.objects[0].slots[1] = FunctionLink(FunctionEntryTarget(script2.objects[0].uid, 5))
        with pytest.raises(DanglingLinkError):
            script2.compile()


# --------------------------------------------------------------------------- #
# Strings & Script Digest                                                     #
# --------------------------------------------------------------------------- #

class TestStringsAndDigest:
    def test_set_string_index_updates_all_b8_across_objects_or_inserts_when_absent(self):
        b8 = EC.set_string_index(0xD80000)
        ret = EC.return_cmd()
        script = _make_script([ret], [b8, ret])

        script.set_string_index(0xDE1234)
        assert [s.command for s in script.get_owned_function(0, 0).body] == [ret]
        assert [s.command for s in script.get_owned_function(1, 0).body] == [
            EC.set_string_index(0xDE1234), ret
        ]

        # Script with strings but no 0xB8 inserts one into Obj 0 Startup
        no_b8 = _make_script([ret])
        no_b8.add_py_string("Hi!{null}")
        no_b8.set_string_index(0xDF5678)
        assert no_b8.get_string_index() == 0xDF5678
        assert no_b8.get_owned_function(0, 0).body[0].command == EC.set_string_index(0xDF5678)

        # On Platform.PC, inserting a missing 0xB8 uses 1-byte table index (2 bytes total)
        pc = _make_script([ret], platform=Platform.PC)
        pc.add_py_string("PC{null}")
        pc.set_string_index(7)
        pc_b8 = pc.get_owned_function(0, 0).body[0].command
        assert pc_b8.command == 0xB8
        assert len(pc_b8) == 2
        assert pc_b8.to_bytearray() == bytearray([0xB8, 0x07])
        assert pc.get_string_index() == 7

    def test_get_obj_strings_returns_only_object_referenced_strings(self):
        script = _make_script([EC.auto_text_box(0), EC.return_cmd()], [EC.auto_text_box(1), EC.return_cmd()])
        script.add_py_string("Zero{null}")
        script.add_py_string("One{null}")
        s0 = script.get_obj_strings(0)
        s1 = script.get_obj_strings(1)
        assert list(s0.keys()) == [0]
        assert list(s1.keys()) == [1]
        assert s0[0] == script.strings[0]
        assert s1[1] == script.strings[1]

    def test_script_digest_changes_on_bytecode_or_string_edit(self):
        s0 = CTString.from_ascii("Hello{null}")
        s0.compress()
        script = _make_script([EC.return_cmd()])
        script.strings = [s0]

        d0 = script_digest(script)
        s1 = CTString.from_ascii("Goodbye{null}")
        s1.compress()
        script.strings[0] = s1
        d1 = script_digest(script)
        assert d0 != d1

        script.insert_command(script.get_owned_function(0, 0), 0, EC.pause(1))
        d2 = script_digest(script)
        assert d1 != d2
