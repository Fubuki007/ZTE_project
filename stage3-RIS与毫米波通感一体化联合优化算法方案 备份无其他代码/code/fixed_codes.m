function [codes,step] = fixed_codes(x,bits,peak)
% 用一个二进制步长为整块复数编码，实部和虚部各占 bits 位。
if nargin < 3
    peak = max(abs(x),[],'all');
end
upper = 2^(bits-1)-1;
lower = -2^(bits-1);
if peak == 0
    step = 1;
else
    step = 2^ceil(log2(peak/upper));
end
codes = complex(min(upper,max(lower,round(real(x)./step))), ...
                min(upper,max(lower,round(imag(x)./step))));
end
