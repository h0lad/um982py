/*
 * NDS32 RAM reader for the receiver boot menu at load address 0x200000.
 * After upload it prints the banner "UM982RAM2\r\n" and answers
 * requests built from little-endian u32 words:
 *   'Z' + address + length -> read receiver memory, 1..65536 bytes,
 *                             as one LZ4 block. Replies "URZ1", the
 *                             echoed address and length, the block,
 *                             its byte count and the word sum of the
 *                             bytes read.
 *   'M' + address + length -> read receiver memory, 0..4096 bytes,
 *                             replies "URD1", the echoed address and
 *                             length, the bytes and their word sum.
 *   'F' + routine + offset + length -> read SPI flash through the
 *                             resident read routine, 32 bytes per call.
 *   'Q' -> reset. The receiver restarts the application from flash.
 * The compressor keeps a 4096-entry hash table at 0x211000 and verifies
 * every candidate byte by byte, so the table needs no initialization.
 * It follows the LZ4 end-of-block rules: the last five bytes are literals
 * and no match starts within the last twelve bytes.
 * Rebuild with an NDS32 assembler at -Ttext=0x200000 using 32-bit
 * instruction encodings, and compare the result against the shipped
 * reader.bin before use.
 */
 .text
 .globl _start
_start:
 sethi $sp, 0x21f
 ori $sp, $sp, 0
 sethi $s7, 0xc2060
 ori $s7, $s7, 0
 sethi $s3, hi20(banner)
 ori $s3, $s3, lo12(banner)
banner_loop:
 lbi.bi $a0, [$s3], 1
 beqz $a0, request
 jal uart_tx
 j banner_loop
request:
 jal uart_rx
 ori $s5, $a0, 0
 movi $t1, 0x51
 beq $s5, $t1, reset
 movi $t1, 0x5a
 beq $s5, $t1, compressed
 movi $t1, 0x4d
 beq $s5, $t1, memory
 movi $t1, 0x46
 bne $s5, $t1, request
 jal get_word
 ori $s6, $a0, 0
memory:
 jal get_word
 ori $s0, $a0, 0
 jal get_word
 ori $s4, $a0, 0
 movi $t1, 4096
 slt $t2, $t1, $s4
 bnez $t2, request
 ori $s3, $s0, 0
 movi $t1, 0x46
 bne $s5, $t1, frame

 /* 32-byte SPI reads avoid RX FIFO overrun with caches disabled. */
 movi $s8, 0
flash_chunk:
 add $a0, $s0, $s8
 sethi $a1, 0x210
 add $a1, $a1, $s8
 sub $a2, $s4, $s8
 movi $t1, 32
 slt $t2, $t1, $a2
 cmovn $a2, $t1, $t2
 jral $lp, $s6
 addi $s8, $s8, 32
 slt $t2, $s8, $s4
 bnez $t2, flash_chunk
 sethi $s3, 0x210
 ori $s3, $s3, 0
frame:
 sethi $a0, 0x31445
 ori $a0, $a0, 0x255
 jal put_word
 ori $a0, $s0, 0
 jal put_word
 ori $a0, $s4, 0
 jal put_word
 ori $s1, $s4, 0
 movi $s2, 0
data_loop:
 beqz $s1, checksum
 lbi.bi $a0, [$s3], 1
 add $s2, $s2, $a0
 jal uart_tx
 addi $s1, $s1, -1
 j data_loop
checksum:
 ori $a0, $s2, 0
 jal put_word
 j request

 /*
  * s0 start, s1 end, s2 byte sum, s3 literal anchor, s4 match length,
  * s5 cursor, s6 last match start, s8 match end limit, a1 the four bytes
  * at the cursor, a2 hash multiplier, p0 hash table, p1 block bytes.
  */
compressed:
 jal get_word
 ori $s0, $a0, 0
 jal get_word
 ori $s4, $a0, 0
 beqz $s4, request
 sethi $t1, 0x10
 slt $t2, $t1, $s4
 bnez $t2, request
 sethi $a0, 0x315a5
 ori $a0, $a0, 0x255
 jal put_word
 ori $a0, $s0, 0
 jal put_word
 ori $a0, $s4, 0
 jal put_word
 add $s1, $s0, $s4
 movi $s2, 0
 movi $p1, 0
 ori $s3, $s0, 0
 ori $s5, $s0, 0
 addi $s6, $s1, -12
 addi $s8, $s1, -5
 sethi $p0, 0x211
 sethi $a2, 0x9e377
 ori $a2, $a2, 0x9b1
 movi $t1, 13
 slt $t2, $s4, $t1
 bnez $t2, last_literals
 jal load_word
search:
 slt $t2, $s6, $s5
 bnez $t2, last_literals
 mul $t3, $a1, $a2
 srli $t3, $t3, 20
 lw $t4, [$p0 + ($t3 << 2)]
 sw $s5, [$p0 + ($t3 << 2)]
 slt $t2, $t4, $s0
 bnez $t2, advance
 slt $t2, $t4, $s5
 beqz $t2, advance
 sub $t5, $s5, $t4
 sethi $t6, 0x10
 slt $t2, $t5, $t6
 beqz $t2, advance
 movi $s4, 0
 movi $t9, 0
compare:
 add $t1, $s5, $s4
 slt $t2, $t1, $s8
 beqz $t2, compared
 lbi $t8, [$t1 + 0]
 add $t1, $t4, $s4
 lbi $t1, [$t1 + 0]
 bne $t8, $t1, compared
 add $t9, $t9, $t8
 addi $s4, $s4, 1
 j compare
compared:
 movi $t1, 4
 slt $t2, $s4, $t1
 bnez $t2, advance
 add $s2, $s2, $t9
 sub $a3, $s5, $s3
 addi $a4, $s4, -4
 ori $a5, $t5, 0
 jal emit_sequence
 add $s5, $s5, $s4
 ori $s3, $s5, 0
 slt $t2, $s6, $s5
 bnez $t2, last_literals
 jal load_word
 j search
advance:
 addi $s5, $s5, 1
 lbi $t1, [$s5 + 3]
 srli $a1, $a1, 8
 slli $t1, $t1, 24
 or $a1, $a1, $t1
 j search
last_literals:
 sub $a3, $s1, $s3
 movi $a4, -1
 jal emit_sequence
 ori $a0, $p1, 0
 jal put_word
 ori $a0, $s2, 0
 jal put_word
 j request

 /* Emit a3 literals from s3, then a match of a4 + 4 bytes at offset a5.
  * A negative a4 ends the block with literals only. */
emit_sequence:
 addi $sp, $sp, -8
 swi $lp, [$sp + 0]
 swi $a4, [$sp + 4]
 movi $t1, 15
 ori $t2, $a3, 0
 slt $t3, $a3, $t1
 cmovz $t2, $t1, $t3
 movi $t4, 0
 bltz $a4, token
 ori $t4, $a4, 0
 slt $t3, $a4, $t1
 cmovz $t4, $t1, $t3
token:
 slli $a0, $t2, 4
 or $a0, $a0, $t4
 jal out_byte
 movi $t1, 15
 slt $t3, $a3, $t1
 bnez $t3, literals
 ori $a4, $a3, 0
 jal out_length
literals:
 beqz $a3, match
 lbi.bi $a0, [$s3], 1
 add $s2, $s2, $a0
 jal out_byte
 addi $a3, $a3, -1
 j literals
match:
 lwi $a4, [$sp + 4]
 bltz $a4, emitted
 andi $a0, $a5, 0xff
 jal out_byte
 srli $a0, $a5, 8
 jal out_byte
 movi $t1, 15
 slt $t3, $a4, $t1
 bnez $t3, emitted
 jal out_length
emitted:
 lwi $lp, [$sp + 0]
 addi $sp, $sp, 8
 ret $lp

 /* Emit the LZ4 length extension of a4 >= 15. */
out_length:
 addi $sp, $sp, -4
 swi $lp, [$sp + 0]
 addi $a4, $a4, -15
length_loop:
 movi $a0, 255
 slt $t3, $a4, $a0
 bnez $t3, length_last
 jal out_byte
 addi $a4, $a4, -255
 j length_loop
length_last:
 ori $a0, $a4, 0
 jal out_byte
 lwi $lp, [$sp + 0]
 addi $sp, $sp, 4
 ret $lp

 /* a1 = the four bytes at the cursor, little-endian. */
load_word:
 lbi $a1, [$s5 + 0]
 lbi $t1, [$s5 + 1]
 slli $t1, $t1, 8
 or $a1, $a1, $t1
 lbi $t1, [$s5 + 2]
 slli $t1, $t1, 16
 or $a1, $a1, $t1
 lbi $t1, [$s5 + 3]
 slli $t1, $t1, 24
 or $a1, $a1, $t1
 ret $lp

get_word:
 addi $sp, $sp, -4
 swi $lp, [$sp + 0]
 movi $t3, 0
 movi $t2, 0
get_next:
 jal uart_rx
 sll $a0, $a0, $t2
 or $t3, $t3, $a0
 addi $t2, $t2, 8
 movi $t1, 32
 bne $t2, $t1, get_next
 ori $a0, $t3, 0
 lwi $lp, [$sp + 0]
 addi $sp, $sp, 4
 ret $lp

put_word:
 addi $sp, $sp, -4
 swi $lp, [$sp + 0]
 ori $t3, $a0, 0
 movi $t2, 4
put_next:
 andi $a0, $t3, 0xff
 jal uart_tx
 srli $t3, $t3, 8
 addi $t2, $t2, -1
 bnez $t2, put_next
 lwi $lp, [$sp + 0]
 addi $sp, $sp, 4
 ret $lp

 /* Count one LZ4 block byte, then send it. */
out_byte:
 addi $p1, $p1, 1
uart_tx:
 lwi $t0, [$s7 + 0x14]
 andi $t0, $t0, 0x20
 beqz $t0, uart_tx
 swi $a0, [$s7 + 0]
 ret $lp

uart_rx:
 lwi $t0, [$s7 + 0x14]
 andi $t0, $t0, 1
 beqz $t0, uart_rx
 lwi $a0, [$s7 + 0]
 andi $a0, $a0, 0xff
 ret $lp

reset:
 sethi $t1, 0xc2000
 ori $t1, $t1, 0
 lwi $t0, [$t1 + 0x3c]
 ori $t0, $t0, 1
 swi $t0, [$t1 + 0x3c]
hang:
 j hang
 .align 2
banner:
 .asciz "UM982RAM2\r\n"
