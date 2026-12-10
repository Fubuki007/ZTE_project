function value = fixed_matmul(a,b,bits)
% 输入为定点整数码，复乘和点积全精度累加，最后恢复物理量纲。
if bits == 0
    value = a*b;
    return;
end
real_operands = isreal(a) && isreal(b);
[a,step_a] = fixed_codes(a,bits);
[b,step_b] = fixed_codes(b,bits);
sum_bits = 2*bits-1+ceil(log2(size(a,2)));
if sum_bits <= 53
    % 双精度可精确表示该范围的整数。
    value = a*b;
elseif sum_bits <= 62
    % 拆分 A，保证两个 BLAS 部分和各自精确，再在 int64 中合并。
    shift = sum_bits-53;
    radix = 2^shift;
    high = complex(floor(real(a)/radix),floor(imag(a)/radix));
    low_product = (a-high*radix)*b;
    high_product = high*b;
    real_sum = bitshift(int64(real(high_product)),shift)+int64(real(low_product));
    imag_sum = bitshift(int64(imag(high_product)),shift)+int64(imag(low_product));
    value = complex(double(real_sum),double(imag_sum));
else
    % 32 位的长点积可能溢出 int64。分成 16 位整数块，进位后再恢复量纲。
    assert(bits <= 32 && size(a,2) <= 2^20,'Fixed-point dot product exceeds the supported accumulator range.');
    radix = 2^16;
    ah = complex(floor(real(a)/radix),floor(imag(a)/radix));
    bh = complex(floor(real(b)/radix),floor(imag(b)/radix));
    al = a-ah*radix;
    bl = b-bh*radix;
    low = al*bl;
    middle = ah*bl+al*bh;
    high = ah*bh;
    value = complex(combine(real(low),real(middle),real(high)), ...
                    combine(imag(low),imag(middle),imag(high)));
end
value = value*(step_a*step_b);
if real_operands
    value = real(value);
end
end

function value = combine(low,middle,high)
mask = int64(2^16-1);
low = int64(low);
middle = int64(middle)+bitshift(low,-16);
high = int64(high)+bitshift(middle,-16);
% 保留抵消后的低位，仅在恢复到 double 时做最后一次舍入。
value = double(high)*2^32+(double(bitand(middle,mask))*2^16+double(bitand(low,mask)));
end
