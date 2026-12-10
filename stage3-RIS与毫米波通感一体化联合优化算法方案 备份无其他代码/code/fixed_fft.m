function y = fixed_fft(x,n,dim,bits)
% 混合基 Cooley–Tukey。每级定点旋转和小基 DFT 后重新量化。
if bits == 0
    y = fft(x,n,dim);
    return;
end
if dim == 2
    y = fixed_fft(x.',n,1,bits).';
    return;
end
if size(x,1) < n
    x(end+1:n,:) = 0;
end
radices = [];
remaining = n;
for radix = [11 9 8 7 5 4 3 2]
    while mod(remaining,radix) == 0
        radices(end+1) = radix; %#ok<AGROW>
        remaining = remaining/radix;
    end
end
assert(remaining == 1,'Unsupported FFT length %d.',n);
stages = cell(numel(radices),2);
width = n;
for k = 1:numel(radices)
    radix = radices(k);
    inner = width/radix;
    stages{k,1} = fixed_quantize(exp(-2j*pi/width*(0:inner-1).'*(0:radix-1)),bits,1);
    stages{k,2} = fixed_quantize(exp(-2j*pi/radix*(0:radix-1).'*(0:radix-1)),bits,1);
    width = inner;
end
y = complex(zeros(n,size(x,2)));
for first = 1:64:size(x,2)
    ix = first:min(first+63,size(x,2));
    block = fixed_quantize(x(1:n,ix),bits);
    y(:,ix) = transform(block,radices,stages,bits);
end
end

function y = transform(x,radices,stages,bits)
if isempty(radices)
    y = x;
    return;
end
[n,columns] = size(x);
radix = radices(1);
inner = n/radix;
group = reshape(permute(reshape(x,radix,inner,columns),[2 1 3]),inner,[]);
group = transform(group,radices(2:end),stages(2:end,:),bits);
group = fixed_quantize(reshape(group,inner,radix,columns).*stages{1,1},bits);
packed = reshape(permute(group,[2 1 3]),radix,[]);
if bits > 24
    rows = fixed_matmul(stages{1,2},packed,bits);
else
    % 低位宽下，复数短点积在双精度整数有效范围内。
    rows = stages{1,2}*packed;
end
y = fixed_quantize(reshape(permute(reshape(rows,radix,inner,columns),[2 1 3]),n,[]),bits);
end
