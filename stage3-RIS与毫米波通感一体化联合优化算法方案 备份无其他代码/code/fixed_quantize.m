function y = fixed_quantize(x,bits,peak)
% bits=0 是同一数值算法的双精度参考。
if bits == 0 || isempty(x)
    y = x;
    return;
end
if nargin < 3
    peak = max(abs(x),[],'all');
end
[code,step] = fixed_codes(x,bits,peak);
y = code.*step;
if isreal(x)
    y = real(y);
end
end
